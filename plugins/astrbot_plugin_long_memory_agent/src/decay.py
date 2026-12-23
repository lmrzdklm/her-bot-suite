# -*- coding: utf-8 -*-
"""遗忘曲线（借鉴 astrbot_plugin_human_like_memory 的思路，自己实现，未拷代码）。

记忆不是"存进去就一直一样重要"：越久不碰越淡，被想起/被强化会回弹。
这里只做**排序权重 + 注入过滤**，不删任何原始记录——原文、修订、证据都还在库里，
只是强度掉进遗忘库（<0.15）的默认不再进注入，需要时还能被关键词/向量检索拉起来。

两条速度（2026-11-28 按数据校准）：
    - 话题（topic）是"聊过的事"，3 天不碰就淡一档、约 6 天掉进遗忘库；
    - 事实/偏好/关系/约定（fact/preference/relationship/decision/task/conflict）是
      "认得的人与事"，半衰期 60 天，约 4 个月不碰才会掉进遗忘库。
  之前所有条目都按 0.05/h 衰减（半衰期约 7 小时），结果 848 条里 847 条都被判成
  "遗忘"，阈值形同虚设；现在按人类尺度重调，强度才有区分度。

公式：
    base = importance**0.8 * exp(-k * hours / max(0.3, importance))
           k = ln2 / (2 * 半衰期小时)，使 imp=0.5 时正好按半衰期衰减
    bonus = 0.08 * (recalls + 0.5 * reinforce)，封顶 0.4
    strength = min(1.0, base + bonus)

分档（日志与审阅用；< FAINT 不再进注入预算，但**不删**）：
    >= 0.45  鲜活（正常注入）
    0.15~0.45 变淡（还注入，排后面）
    <  0.15  遗忘库（注入时跳过；检索/工具仍能拉起）
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

STRONG = 0.45
FAINT = 0.15

# 半衰期（天）：imp=0.5 的条目放这么久、期间没人想起，强度减半。
HALFLIFE_DAYS = {
    "topic": 3.0,
    "joke": 7.0,
    "task": 14.0,
    "fact": 60.0,
    "preference": 60.0,
    "relationship": 60.0,
    "decision": 60.0,
    "conflict": 60.0,
    "rule": 60.0,
}
DEFAULT_HALFLIFE_DAYS = 45.0


def _k_for(kind: str, half_life_factor: float = 1.0) -> float:
    """衰减系数：使 imp=0.5 的条目在给定天数后强度减半。

    half_life_factor：半衰期倍数（>1 留得久、<1 淡得快），默认 1.0 与旧行为完全一致。
    情绪效价衰减（DSH_EMOTION_DECAY_MODE=on）会按效价把系数传进来。
    """
    days = HALFLIFE_DAYS.get(str(kind or "").strip().lower(), DEFAULT_HALFLIFE_DAYS)
    try:
        factor = float(half_life_factor)
    except (TypeError, ValueError):
        factor = 1.0
    if factor != factor or factor <= 0:
        factor = 1.0
    factor = min(10.0, max(0.1, factor))
    days = max(0.5, float(days)) * factor
    return math.log(2.0) / (2.0 * days * 24.0)


def _hours_between(then: str, now: datetime | None = None) -> float:
    """两个 ISO 时间差多少小时；解析失败返回 0（当作刚刚）。"""
    if not then:
        return 0.0
    try:
        stamp = datetime.fromisoformat(str(then).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    return max(0.0, (ref - stamp).total_seconds() / 3600.0)


def strength(importance: float, last_touch: str, recalls: int = 0,
             reinforce: int = 0, now: datetime | None = None,
             kind: str = "", half_life_factor: float = 1.0) -> float:
    """一条记忆此刻的强度 0~1（half_life_factor 默认 1.0 = 旧行为）。"""
    try:
        imp = min(max(float(importance), 0.0), 1.0)
    except (TypeError, ValueError):
        imp = 0.5
    imp = max(imp, 0.05)
    hours = _hours_between(last_touch, now)
    base = (imp ** 0.8) * math.exp(-_k_for(kind, half_life_factor) * hours / max(0.3, imp))
    bonus = min(0.4, 0.08 * (max(0, int(recalls or 0)) + 0.5 * max(0, int(reinforce or 0))))
    return min(1.0, base + bonus)


def bucket(value: float) -> str:
    if value >= STRONG:
        return "鲜活"
    if value >= FAINT:
        return "变淡"
    return "遗忘库"


def rank_key(importance: float, updated_at: str, recall_at: str = "",
             recalls: int = 0, reinforce: int = 0, kind: str = "",
             half_life_factor: float = 1.0):
    """排序键：先按强度，再按最近触碰时间（同强度新的在前）。"""
    last = recall_at or updated_at
    return (strength(importance, last, recalls, reinforce, kind=kind,
                     half_life_factor=half_life_factor), last or "")
