# -*- coding: utf-8 -*-
"""中文触觉词识别：从一句话里认出「碰了哪儿、多大力」。

借 `Tlr18348452080-hub/soma` 的 `plugin/lib/touchwords.mjs`（MIT）整表移植成 Python。
纯本地、零 API、零延迟：只把中文动作词映射成物理量（牛顿 / 接触几何 / 滑动速度），
剩下的交给身体方程。识不出动作就返回空列表。

用在 AstrBot 里的姿势（后续接主线时）：
    events = parse_touch(message_text)
    for ev in events:
        body.note(ev)   # 交给 body_state / sleep_decay 记一条 trace
"""
from __future__ import annotations

# [词, 类型, 基准力N, 接触几何, 滑动速度, 没说部位时的默认部位]
ACTS: list[tuple[str, str, float, str, float | None, str]] = [
    ("掐", "touch", 20, "tip", None, "forearm"),
    ("拧", "touch", 18, "tip", None, "forearm"),
    ("捏", "touch", 10, "tip", None, "cheek"),
    ("戳", "touch", 5, "tip", None, "chest"),
    ("捅", "touch", 6, "tip", None, "chest"),
    ("敲", "touch", 6, "tip", None, "scalp"),
    ("拍", "touch", 12, "flat", None, "shoulder"),
    ("扇", "touch", 15, "flat", None, "cheek"),
    ("锤", "touch", 25, "flat", None, "shoulder"),
    ("打", "touch", 12, "flat", None, "shoulder"),
    ("踢", "touch", 40, "flat", None, "thigh"),
    ("踹", "touch", 45, "flat", None, "thigh"),
    ("踩", "touch", 35, "flat", None, "foot_dorsum"),
    ("咬", "touch", 25, "edge", None, "forearm"),
    ("抓", "touch", 15, "tip", None, "forearm"),
    ("拽", "touch", 15, "tip", None, "forearm"),
    ("扯", "touch", 12, "tip", None, "forearm"),
    ("推", "touch", 10, "flat", None, "chest"),
    ("揉", "touch", 8, "tip", None, "shoulder"),
    ("按", "touch", 10, "flat", None, "shoulder"),
    ("抱", "touch", 4, "flat", None, "back_upper"),
    ("搂", "touch", 4, "flat", None, "waist_side"),
    ("握", "touch", 8, "flat", None, "palm"),
    ("牵", "touch", 5, "flat", None, "palm"),
    ("亲", "touch", 0.5, "flat", None, "cheek"),
    ("吻", "touch", 0.5, "flat", None, "lips"),
    ("靠", "touch", 6, "flat", None, "shoulder"),
    ("贴", "touch", 3, "flat", None, "cheek"),
    ("枕", "touch", 6, "flat", None, "shoulder"),
    ("摸", "stroke", 0.6, "flat", 3.0, "scalp"),
    ("抚", "stroke", 0.5, "flat", 3.0, "scalp"),
    ("摩挲", "stroke", 0.5, "flat", 2.0, "forearm"),
    ("蹭", "stroke", 0.8, "flat", 4.0, "cheek"),
    ("挠", "stroke", 1.2, "edge", 6.0, "back_upper"),
]

# 长词必须排前面：脸颊 / 脸，头皮 / 头，前臂 / 臂（实现里按词长排序覆盖）
PARTS: list[tuple[str, str]] = [
    ("后脑勺", "scalp"), ("脑壳", "scalp"), ("脑袋", "scalp"), ("头皮", "scalp"),
    ("头发", "scalp"), ("头", "scalp"),
    ("额头", "forehead"), ("脸颊", "cheek"), ("脸", "cheek"), ("下巴", "neck_front"),
    ("喉咙", "neck_front"), ("咽喉", "neck_front"), ("脖子", "neck_side"), ("颈", "neck_side"),
    ("肩膀", "shoulder"), ("肩", "shoulder"), ("锁骨", "collarbone"),
    ("胸口", "chest"), ("胸", "chest"), ("肚子", "belly"), ("肚", "belly"), ("腹", "belly"),
    ("腰", "waist_side"), ("后背", "back_upper"), ("背", "back_upper"),
    ("屁股", "hip"), ("臀", "hip"),
    ("手心", "palm"), ("掌心", "palm"), ("手掌", "palm"), ("手背", "dorsum"),
    ("手腕", "forearm"), ("前臂", "forearm"), ("手臂", "forearm"), ("胳膊", "upper_arm"),
    ("手指", "index_tip"), ("指尖", "index_tip"), ("手", "palm"),
    ("大腿", "thigh"), ("膝盖", "knee"), ("膝", "knee"), ("小腿", "calf"), ("腿", "thigh"),
    ("脚踝", "ankle"), ("脚底", "sole"), ("脚趾", "toes"), ("脚背", "foot_dorsum"), ("脚", "foot_dorsum"),
    ("耳朵", "ear_lobe"), ("耳", "ear_lobe"),
    ("嘴唇", "lips"), ("舌尖", "tongue_tip"), ("嘴", "lips"),
]

SOFT = ("轻轻", "轻一点", "温柔", "慢慢", "缓缓", "蜻蜓点水")
HARD = ("死命", "狠狠", "使劲", "用力", "重重", "死死", "拼命")
MID = ("猛", "突然")

_MAX_LEN = 400
_PART_WINDOW = 5.5   # 动作字与部位字的距离上限（字符）

_PART_ORDER = sorted(PARTS, key=lambda pair: len(pair[0]), reverse=True)


def level_at(text: str, index: int) -> float:
    """动作字附近的力度修饰词 → 力度倍率（重 2.0 / 轻 0.35 / 猛 1.5 / 默认 1）。"""
    window = text[max(0, index - 8):index + 8]
    if any(word in window for word in HARD):
        return 2.0
    if any(word in window for word in SOFT):
        return 0.35
    if any(word in window for word in MID):
        return 1.5
    return 1.0


def part_near(text: str, index: int) -> str | None:
    """找离动作字最近的部位；长词优先占位（「手臂」不会被「手」抢走）。"""
    spans: list[tuple[float, str]] = []
    used = [False] * len(text)
    for word, part_id in _PART_ORDER:
        start = text.find(word)
        while start != -1:
            if not any(used[start:start + len(word)]):
                for pos in range(start, start + len(word)):
                    used[pos] = True
                spans.append((start + len(word) / 2.0, part_id))
            start = text.find(word, start + 1)
    best: str | None = None
    best_distance = _PART_WINDOW
    for center, part_id in spans:
        distance = abs(center - index)
        if distance < best_distance:
            best_distance = distance
            best = part_id
    return best


def parse_touch(text: str) -> list[dict]:
    """从一句话里解析触觉动作。

    >>> parse_touch("狠狠掐一把手臂")[0]["forceN"]
    40.0
    >>> parse_touch("轻轻摸一下前臂")[0]["type"]
    'stroke'
    >>> parse_touch("今天写了一整天代码，累死了")
    []
    """
    if not text or not isinstance(text, str):
        return []
    text = text[:_MAX_LEN]
    out: list[dict] = []
    seen: set[str] = set()
    for word, kind, base, contact, speed, default_part in ACTS:
        start = text.find(word)
        while start != -1:
            part = part_near(text, start) or default_part
            key = f"{kind}:{part}"
            if key not in seen:
                seen.add(key)
                event = {
                    "type": kind,
                    "part": part,
                    "forceN": round(base * level_at(text, start), 2),
                    "contact": contact,
                }
                if speed:
                    event["speed"] = speed
                event["at"] = start
                out.append(event)
            start = text.find(word, start + 1)
    out.sort(key=lambda ev: ev["at"])
    for event in out:
        event.pop("at", None)
    return out


# ── 严格模式：只认「动作 + 明确部位」────────────────────────
# 实测（2026-11-30，真实群聊 1833 条）：宽松模式命中 176 条，219 个动作实例里 179 个（82%）
# 部位是靠默认值瞎填的——「打两把」「打射手」「按键盘」「靠运气」全被当成摸身体。
# 所以接线只用严格模式：找不到明确部位就不算触觉；图片/表情的描述文本一律不算。

_IMAGE_MARKS = ("[图片]", "[表情包]", "[CQ:image", "[动画表情]")
# 含部位字但根本不是身体的词：不屏蔽的话「打射手」会被认成摸手心、「抱佛脚」认成抱脚
_PART_COMPOUNDS = (
    "射手", "手机", "手表", "手速", "手气", "手段", "手办", "手法", "手感", "手势", "手头", "手续",
    "对手", "高手", "新手", "老手", "帮手", "联手", "随手", "伸手", "拿手", "一手", "二手",
    "好手", "快手", "扶手", "把手", "动手", "出手", "失手", "得手", "空手", "下手", "上手",
    "拍手", "握手", "携手", "手脚", "佛脚",
    "手抖", "手滑", "手残", "手贱", "手快", "手稳", "手欠", "手生", "脚本", "墙角", "山脚", "脚色", "嘴硬", "嘴巴子?",
    "臉?", "耳机", "耳返", "耳目",
)
# 「打」在中文里太泛（打游戏/打本/打排位），只有明确部位时才认
_AMBIGUOUS_VERBS = {"打"}
_GAME_WORDS = ("游戏", "打本", "打怪", "打局", "打排位", "打野", "打完", "打输", "打赢", "打一把", "打两把")


def _is_image_text(text: str) -> bool:
    head = text[:24]
    return any(mark in head for mark in _IMAGE_MARKS)


def parse_touch_strict(text: str) -> list[dict]:
    """严格版 `parse_touch`：必须有明确部位，且排除图片描述与游戏语境。

    返回结构同 `parse_touch`。用于接线（宽松版留给单测/调试）。
    """
    if not text or not isinstance(text, str):
        return []
    if _is_image_text(text):
        return []
    text = text[:_MAX_LEN]
    # 把「射手/佛脚」这类词掩成等长占位符（不用删，保持下标不变）
    masked = text
    for comp in _PART_COMPOUNDS:
        if "?" in comp:
            continue
        pos = masked.find(comp)
        while pos != -1:
            masked = masked[:pos] + ("□" * len(comp)) + masked[pos + len(comp):]
            pos = masked.find(comp, pos + len(comp))
    text = masked
    out: list[dict] = []
    seen: set[str] = set()
    for word, kind, base, contact, speed, default_part in ACTS:
        start = text.find(word)
        while start != -1:
            part = part_near(text, start)
            if part is None:
                start = text.find(word, start + 1)
                continue                      # 没有明确部位 → 不认
            window = text[max(0, start - 8):start + 8]
            if word in _AMBIGUOUS_VERBS and any(g in window for g in _GAME_WORDS):
                start = text.find(word, start + 1)
                continue
            key = f"{kind}:{part}"
            if key not in seen:
                seen.add(key)
                event = {
                    "type": kind,
                    "part": part,
                    "forceN": round(base * level_at(text, start), 2),
                    "contact": contact,
                }
                if speed:
                    event["speed"] = speed
                event["at"] = start
                out.append(event)
            start = text.find(word, start + 1)
    out.sort(key=lambda ev: ev["at"])
    for event in out:
        event.pop("at", None)
    return out


def touch_summary(text: str) -> str:
    """一句话概括解析结果（日志/提示词用）。"""
    events = parse_touch(text)
    if not events:
        return ""
    parts = "、".join(dict.fromkeys(ev["part"] for ev in events))
    return f"{len(events)} 个触觉动作（{parts}）"
