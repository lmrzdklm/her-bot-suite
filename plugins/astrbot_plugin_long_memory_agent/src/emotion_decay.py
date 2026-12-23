# -*- coding: utf-8 -*-
"""情绪效价 × 语义衰减（影子用，2026-12-18）。

借《最完整，最朴实，最适合大众的记忆系统》里一条：负面情绪的记忆淡得快，
正向温暖的多留一会儿。我们语义层半衰期只按 kind 分档，这里只做对照观察：

- 给半衰期乘一个按情绪效价（-1..1）变化的系数：负面 <1（淡得快）、正向 >1（留得久）；
- **当前只打日志，不改排序、不进 prompt、不写库**（回滚：DSH_EMOTION_DECAY_SHADOW=0）；
- 系数取保守档（正向最多 ×1.5、负向最多 ×0.5），避免把偏好刷重；
- 效价来自 mood_events（写入时那句明显起伏的话），按记忆的 evidence message_id 对上。

纯函数：不读盘、不写盘、不调模型，任何坏输入都不抛异常。
"""
from __future__ import annotations

import os

_OFF_VALUES = {"0", "off", "false", "no"}

NEUTRAL_FACTOR = 1.0
POSITIVE_FACTOR = 1.5   # valence = +1 时的半衰期倍数
NEGATIVE_FACTOR = 0.5   # valence = -1 时的半衰期倍数
MIN_ABS_VALENCE = 0.05  # 太小当噪声，按中性看


def shadow_enabled() -> bool:
    """DSH_EMOTION_DECAY_SHADOW 默认开；设 0/off/false/no 关。"""
    try:
        raw = os.environ.get("DSH_EMOTION_DECAY_SHADOW", "1")
        return str(raw).strip().lower() not in _OFF_VALUES
    except Exception:
        return False


def on_enabled() -> bool:
    """正式生效开关（2026-12-22）：DSH_EMOTION_DECAY_MODE=on 才把效价系数用于排序。"""
    try:
        raw = os.environ.get("DSH_EMOTION_DECAY_MODE", "log")
        return str(raw).strip().lower() in ("1", "on", "true", "yes")
    except Exception:
        return False


def _clean_valence(valence) -> float:
    try:
        value = float(valence)
    except (TypeError, ValueError):
        return 0.0
    if value != value:  # NaN
        return 0.0
    return max(-1.0, min(1.0, value))


def half_life_factor(valence) -> float:
    """效价 → 半衰期系数：负 <1、正 >1、中性/坏值 = 1。"""
    value = _clean_valence(valence)
    if abs(value) < MIN_ABS_VALENCE:
        return NEUTRAL_FACTOR
    if value > 0:
        return NEUTRAL_FACTOR + (POSITIVE_FACTOR - NEUTRAL_FACTOR) * value
    return NEUTRAL_FACTOR + (NEUTRAL_FACTOR - NEGATIVE_FACTOR) * value


def mean_valence(events) -> float | None:
    """一组 mood_event（dict 或数字）的平均效价；没有有效值返回 None。"""
    values: list[float] = []
    for event in events or ():
        try:
            raw = event.get("valence") if isinstance(event, dict) else event
        except Exception:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value != value:
            continue
        values.append(max(-1.0, min(1.0, value)))
    if not values:
        return None
    return sum(values) / len(values)


def compare(entries, top_n: int = 10) -> dict:
    """对照「原排序 vs 乘了效价系数的排序」。

    entries: 每项 dict，字段 id/subject/kind/importance/updated_at/
             last_recall_at/recall_count/reinforce_count/valence。
    只比有情绪效价的条目；返回换入/换出名单与统计。坏输入返回空结果。
    """
    from .decay import strength

    rows = []
    for item in entries or ():
        if not isinstance(item, dict):
            continue
        valence = _clean_valence(item.get("valence"))
        if abs(valence) < MIN_ABS_VALENCE:
            continue
        try:
            factor = half_life_factor(valence)
            last_touch = str(item.get("last_recall_at") or item.get("updated_at") or "")
            importance = float(item.get("importance", 0.5) or 0.5)
            recalls = int(item.get("recall_count", 0) or 0)
            reinforce = int(item.get("reinforce_count", 0) or 0)
            kind = str(item.get("kind", "") or "")
            base = strength(importance, last_touch, recalls, reinforce, kind=kind)
            adjusted = strength(importance, last_touch, recalls, reinforce,
                                kind=kind, half_life_factor=factor)
        except Exception:
            continue
        rows.append({
            "id": str(item.get("id", "") or ""),
            "subject": str(item.get("subject", "") or "")[:16],
            "valence": valence,
            "factor": factor,
            "base": base,
            "adjusted": adjusted,
        })
    if not rows:
        return {"count": 0, "negative": 0, "positive": 0, "top_n": 0,
                "gained": [], "lost": [], "changed": 0}
    k = max(1, min(int(top_n or 10), len(rows)))
    base_top = sorted(rows, key=lambda r: (r["base"], r["id"]), reverse=True)[:k]
    adj_top = sorted(rows, key=lambda r: (r["adjusted"], r["id"]), reverse=True)[:k]
    base_ids = {r["id"] for r in base_top}
    adj_ids = {r["id"] for r in adj_top}
    gained = [r for r in adj_top if r["id"] not in base_ids]
    lost = [r for r in base_top if r["id"] not in adj_ids]
    return {
        "count": len(rows),
        "negative": sum(1 for r in rows if r["valence"] < 0),
        "positive": sum(1 for r in rows if r["valence"] > 0),
        "top_n": k,
        "gained": [(r["id"], r["subject"]) for r in gained],
        "lost": [(r["id"], r["subject"]) for r in lost],
        "changed": len(gained),
    }


def shadow_summary(stats: dict) -> str:
    """compare() 结果 → 一行可读日志片段。"""
    try:
        gained = "、".join(name or eid[:8] for eid, name in (stats.get("gained") or [])[:3])
        lost = "、".join(name or eid[:8] for eid, name in (stats.get("lost") or [])[:3])
        head = "有情绪=%d 负=%d 正=%d top%d换入=%d" % (
            int(stats.get("count", 0) or 0), int(stats.get("negative", 0) or 0),
            int(stats.get("positive", 0) or 0), int(stats.get("top_n", 0) or 0),
            int(stats.get("changed", 0) or 0))
        if gained or lost:
            head += " +[%s] -[%s]" % (gained or "-", lost or "-")
        return head
    except Exception:
        return ""
