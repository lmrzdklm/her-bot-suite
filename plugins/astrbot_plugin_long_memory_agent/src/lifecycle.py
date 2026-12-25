# -*- coding: utf-8 -*-
"""记忆卡生命周期可视 / 置顶（2026-12-26 借 ProjectViVY 第 2/5/6 集）。

给每条记忆一个可读阶段：新鲜 → 活跃 → 降温 → 冷存 → 归档；
置顶卡不受清晰度衰减影响，检索时获得小幅加分；只渲染/排位，不改库。
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

STAGES = ("fresh", "active", "cooling", "cold", "archived")
_LABEL = {"fresh": "新鲜", "active": "活跃", "cooling": "降温",
          "cold": "冷存", "archived": "归档"}


def _days_since(text: Any, now: Any = None) -> float:
    try:
        raw = str(text or "").strip()
        if not raw:
            return 999.0
        dt = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        ref = now if isinstance(now, _dt.datetime) else _dt.datetime.now(dt.tzinfo)
        if ref.tzinfo is None and dt.tzinfo is not None:
            ref = ref.replace(tzinfo=dt.tzinfo)
        return max(0.0, (ref - dt).total_seconds() / 86400.0)
    except Exception:
        return 999.0


def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    try:
        return row[name]
    except Exception:
        return getattr(row, name, default)


def stage(row: Any, now: Any = None, pinned: bool = False) -> str:
    if pinned:
        return "fresh"
    status = str(_get(row, "status", "active") or "active")
    if status in {"archived", "deleted", "forgotten"}:
        return "archived"
    if status == "cold":
        return "cold"
    raw_strength = _get(row, "strength", None)
    try:
        strength = float(raw_strength if raw_strength is not None and float(raw_strength) >= 0
                         else 0.5)
    except Exception:
        strength = 0.5
    try:
        recall = int(_get(row, "recall_count", 0) or 0)
    except Exception:
        recall = 0
    try:
        days = _days_since(_get(row, "updated_at", ""), now)
    except Exception:
        days = 999.0
    if days <= 1.0 or recall >= 3:
        return "fresh"
    if strength >= 0.35 and days <= 14.0:
        return "active"
    if days <= 45.0:
        return "cooling"
    return "cold"


def label(stage_name: str) -> str:
    return _LABEL.get(str(stage_name or ""), "未知")


def describe(row: Any, now: Any = None, pinned: bool = False) -> dict:
    st = stage(row, now=now, pinned=pinned)
    subject = str(_get(row, "subject", "") or "")
    try:
        recall = int(_get(row, "recall_count", 0) or 0)
    except Exception:
        recall = 0
    strength = _get(row, "strength", None)
    return {"stage": st, "label": label(st), "pinned": bool(pinned),
            "subject": subject, "recall_count": recall,
            "strength": (float(strength) if strength is not None and float(strength) >= 0 else None)}


def pinned_bonus(pinned: bool) -> float:
    return 0.8 if pinned else 0.0


def order_key(item: Any, now: Any = None) -> tuple:
    """列表排序：置顶 > 新鲜 > 活跃 > 降温 > 冷存 > 归档。"""
    try:
        pinned = bool(item.get("pinned"))
        st = str(item.get("stage") or "active")
    except Exception:
        pinned, st = False, "active"
    rank = STAGES.index(st) if st in STAGES else len(STAGES)
    return (0 if pinned else 1, rank)
