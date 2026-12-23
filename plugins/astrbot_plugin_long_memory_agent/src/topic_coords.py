"""固定主题坐标（2026-12-22 借佳佳海马体）：先定位再决定回不回/注不注。

- 固定 10 个生活轴，每轴带中文锚词；不按向量相似度投票；
- locate(text) 给出最高轴/分数/命中词；没有命中或分数不够 = 未定位；
- 影子模式只打日志；on 模式：本轮消息未定位则 cue 拒注入，候选若明确落在别的轴也丢。
"""
from __future__ import annotations

import re
from typing import Any, Mapping

# 轴顺序即平票时的优先顺序（稳定、可复现）
AXES: dict[str, tuple[str, ...]] = {
    "人物关系": ("妈妈", "爸爸", "爷爷", "奶奶", "家人", "哥哥", "姐姐", "弟弟", "妹妹",
             "老公", "老婆", "男朋友", "女朋友", "朋友", "同事", "同学", "老师", "闺密", "闺蜜"),
    "情绪感受": ("好累", "累了", "难过", "伤心", "开心", "高兴", "生气", "焦虑", "害怕",
             "委屈", "孤独", "想哭", "崩溃", "烦死", "心情", "郁闷", "压力"),
    "工作学习": ("上班", "下班", "工作", "加班", "老板", "项目", "学习", "考试", "作业",
             "复习", "上课", "学校", "读书", "面试", "工资", "实习", "论文", "课"),
    "日常生活": ("吃饭", "睡觉", "起床", "洗澡", "出门", "回家", "天气", "买菜", "做饭",
             "快递", "逛街", "旅游", "熬夜", "早起", "作息", "早饭", "午饭", "晚饭", "喝水"),
    "兴趣娱乐": ("游戏", "动漫", "电影", "音乐", "画画", "唱歌", "小说", "追剧", "视频",
             "摄影", "手工", "宠物", "猫咪", "小狗", "追番", "打本"),
    "约定承诺": ("答应", "约定", "记得", "提醒", "明天", "下次", "周末", "一起", "等你",
             "说好", "别忘", "约好", "后天", "改天"),
    "边界雷点": ("不喜欢", "讨厌", "不要", "不能", "不准", "禁止", "底线", "冒犯",
             "隐私", "别问", "别管", "别叫"),
    "身体状态": ("头疼", "发烧", "感冒", "肚子疼", "胃疼", "嗓子", "生病", "医院",
             "吃药", "不舒服", "姨妈", "痛经", "体重", "减肥", "锻炼", "失眠", "拉肚子"),
    "设备技术": ("电脑", "手机", "代码", "安装", "插件", "配置", "报错", "端口", "服务器",
             "网络", "模型", "token", "备份", "重启", "系统", "程序", "脚本"),
    "地点空间": ("学校", "公司", "宿舍", "床上", "厨房", "外面", "路上", "地铁", "公交",
             "老家", "小区", "房间", "客厅", "楼下", "医院"),
}


def normalize_text(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def locate(text: Any) -> dict[str, Any]:
    """给一句话定位到固定主题轴；无法判定时 located=False（诚实报未定位）。"""
    body = normalize_text(text)
    if not body:
        return {"axis": "", "score": 0, "hits": [], "located": False}
    scores: list[tuple[int, str, list[str]]] = []
    for order, (axis, keywords) in enumerate(AXES.items()):
        hits = [kw for kw in keywords if kw and kw in body]
        if not hits:
            continue
        weight = sum(max(1, len(kw) - 1) for kw in hits)
        scores.append((weight, axis, hits))
    if not scores:
        return {"axis": "", "score": 0, "hits": [], "located": False}
    scores.sort(key=lambda item: (-item[0], list(AXES).index(item[1])))
    weight, axis, hits = scores[0]
    return {
        "axis": axis,
        "score": weight,
        "hits": hits[:5],
        "located": weight >= 1,
    }


def gate(cue_text: Any, candidate_texts: Any) -> dict[str, Any]:
    """给候选做主题闸：返回 keep 布尔列表 + 定位信息。纯函数、不抛。"""
    texts = list(candidate_texts or [])
    cue = locate(cue_text)
    if not cue["located"]:
        return {"location": cue, "keep": [False] * len(texts), "dropped": len(texts),
                "reason": "未定位"}
    keep: list[bool] = []
    for text in texts:
        cand = locate(text)
        keep.append((not cand["located"]) or cand["axis"] == cue["axis"])
    return {"location": cue, "keep": keep,
            "dropped": sum(1 for x in keep if not x), "reason": "同轴"}
