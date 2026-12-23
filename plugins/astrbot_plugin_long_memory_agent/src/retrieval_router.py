"""检索前规则闸：借 dsh-mnemosyne RetrievalPlanner 的「先判要不要查」。

纯正则、零依赖、无副作用。设计原则：**宁可少跳，不可错杀**——只有「明显没内容」
的句子（纯寒暄 / 笑 / 表情 / 「嗯」「在吗」这类 / strip 后长度 < 4）才 skip；
其余一律返回 need_vector=True，让上层照常向量检索。

固定接口（跨人协作点，签名别改）：
    route(query) -> {"skip": bool, "domains": tuple, "need_vector": bool, "reason": str}

2026-12-03 五件借鉴（审计 §2.3）。
"""
from __future__ import annotations

import re
from typing import Any

# 语气词 / 寒暄 / 应答：整句**只由这些片段组成**时才算没内容。
# 用 fullmatch 逐段吃掉，不会因为句子里含「嗯」就误跳（如「嗯我今天加班」照常检索）。
_FILLER_ALT = (
    r"嗯+|恩+|哦+|噢+|喔+|呃+|啊+|呀+|哈+|嘿+|嘻+|呵+|诶+|欸+|唉+|喂+"
    r"|在吗|在么|在不在|在不在呀|在|在的"
    r"|你好|您好|早上好|早安|中午好|下午好|晚上好|晚安|午安|好|好的|好吧|好呀|行|可以|收到"
    r"|ok|okay|okk|嗯嗯|哈哈|嘿嘿|呵呵|嘻嘻|拜拜|再见|谢谢|多谢|辛苦了|么么|摸摸|抱抱"
    r"|呢|吧|啦|了|嘛|哒|喔"
)
_GREETING_RE = re.compile(r"(?:" + _FILLER_ALT + r")+", re.IGNORECASE)

# 去掉标点 / 空白 / 表情 / 符号（\W 在 Unicode 下已含标点和符号，emoji 也在这里）
_NOISE_RE = re.compile(r"[\W_]+", re.UNICODE)

# 轻量领域标签：只用于日志/影子统计，不参与 skip 判定（错了也不影响检索）。
_DOMAIN_RULES = (
    ("preference", re.compile(r"喜欢|讨厌|爱吃|爱喝|习惯|偏好|最怕|受不了|不吃|不喝")),
    ("relationship", re.compile(r"关系|朋友|妹妹|姐姐|弟弟|哥哥|家人|主人|对象|男朋友|女朋友|同学|同事")),
    ("task", re.compile(r"提醒|待办|记得|记住|约好|答应|明天|后天|下周|安排|几点|别忘了|作业|截止|deadline")),
    ("fact", re.compile(r"生日|年龄|住在|工作|名字|电话|地址|学校|公司|多大了")),
    ("event", re.compile(r"今天|昨天|刚才|上次|那次|后来|发生|去了|见过")),
)


def _core(text: str) -> str:
    """去掉标点/空白/表情后的「实质字符」串（中文/字母/数字/下划线保留）。"""
    return _NOISE_RE.sub("", str(text or ""))


def _domains(text: str) -> tuple[str, ...]:
    hits: list[str] = []
    raw = str(text or "")
    for name, pattern in _DOMAIN_RULES:
        try:
            if pattern.search(raw):
                hits.append(name)
        except Exception:  # 正则异常绝不能影响路由
            continue
    return tuple(hits)


def route(query: Any) -> dict:
    """判断这句用户消息要不要走记忆检索。

    返回 {"skip": bool, "domains": tuple, "need_vector": bool, "reason": str}。
    任何异常都按「不跳过、照常检索」处理（宁可不省这次 embedding，不可错杀）。
    """
    text = str(query or "")
    stripped = text.strip()
    try:
        if not stripped:
            return {"skip": True, "domains": (), "need_vector": False, "reason": "empty"}
        core = _core(stripped)
        if not core:
            # 纯表情/纯标点：😄😄😄😄、。。。。 之类
            return {"skip": True, "domains": (), "need_vector": False, "reason": "emoji_only"}
        if len(stripped) < 4:
            # 「嗯」「在吗」「晚安呀」「ok」这类单字/短寒暄
            return {"skip": True, "domains": (), "need_vector": False, "reason": "too_short"}
        if _GREETING_RE.fullmatch(core):
            return {"skip": True, "domains": (), "need_vector": False, "reason": "greeting"}
        return {"skip": False, "domains": _domains(stripped), "need_vector": True, "reason": "content"}
    except Exception:  # 兜底：路由绝不抛到主链路
        return {"skip": False, "domains": (), "need_vector": True, "reason": "error_fallback"}
