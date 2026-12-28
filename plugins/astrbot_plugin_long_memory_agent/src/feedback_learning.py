# -*- coding: utf-8 -*-
"""反馈学习 + 偏好新鲜度（2026-12-16，借 Mnemosyne 2.0 的反馈分层）。

来源：canyueY/dsh-mnemosyne README「反馈驱动的学习」——
不同的反馈证据意义不同，Agent 自评不能直接改用户事实。

纯函数，不读库、不写盘、不调模型，方便单测。
"""
from __future__ import annotations
from .common import clamp as _clamp

from datetime import datetime, timezone
from typing import Any

# 信号权重：用户明确纠正/认可 > 实际行为结果 > 自评
SIGNAL_WEIGHTS = {
    "user_explicit": 0.10,
    "outcome": 0.06,
    "self_eval": 0.02,
}

# 自评只留档，不改用户事实
SELF_EVAL_SIGNALS = {"self_eval"}

# 偏好超过这么多天没被重新确认，注入/列表里要标明「未必还有效」
PREFERENCE_STALE_DAYS = 90
FACT_STALE_DAYS = 180

# 2026-12-28 保鲜期三档（借《知识工厂》/记忆库视频）：按变化快慢分 30/90/180 天。
FRESHNESS_TIERS = {
    "task": 30, "decision": 30, "joke": 30,
    "fact": 90, "topic": 90, "conflict": 90,
    "preference": 180, "relationship": 180, "rule": 180,
}
FRESHNESS_DEFAULT_DAYS = 90

CONFIDENCE_FLOOR = 0.05
CONFIDENCE_CEIL = 0.98




def normalize_signal(signal: Any) -> str:
    value = str(signal or "user_explicit").strip().lower()
    if value in ("explicit", "user", "用户", "明确"):
        return "user_explicit"
    if value in ("result", "行为结果", "结果"):
        return "outcome"
    if value in ("self", "自评"):
        return "self_eval"
    return value if value in SIGNAL_WEIGHTS else "user_explicit"


def normalize_polarity(polarity: Any) -> int:
    # 已归一化的 -1/1 再传进来时不能被 str(-1) 误当成 up
    if isinstance(polarity, (int, float)) and not isinstance(polarity, bool):
        return -1 if float(polarity) < 0 else 1
    value = str(polarity or "up").strip().lower()
    if value in ("down", "negative", "-", "-1", "纠正", "否认", "负"):
        return -1
    return 1


def confidence_delta(signal: Any, polarity: Any = "up") -> float:
    """本信号带来的置信度增量（自评恒为 0）。"""
    sig = normalize_signal(signal)
    if sig in SELF_EVAL_SIGNALS:
        return 0.0
    return SIGNAL_WEIGHTS[sig] * normalize_polarity(polarity)


def apply_confidence(current: Any, signal: Any, polarity: Any = "up") -> tuple[float, float]:
    """返回 (新置信度, 实际增量)。自评不改置信度，只留一条档案。"""
    try:
        old = _clamp(float(current), 0.0, 1.0)
    except (TypeError, ValueError):
        old = 0.5
    delta = confidence_delta(signal, polarity)
    new = round(_clamp(old + delta, CONFIDENCE_FLOOR, CONFIDENCE_CEIL), 4)
    return new, round(new - old, 4)


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def age_days(last_confirmed_at: Any, now: Any = None) -> float | None:
    last = _parse_ts(last_confirmed_at)
    if last is None:
        return None
    if now is None:
        current = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        current = _parse_ts(now)
    if current is None:
        return None
    return max(0.0, (current - last).total_seconds() / 86400.0)


def freshness_days(kind: Any = "") -> int:
    """按条目类型取保鲜期天数（临时 30 / 外部事实 90 / 长期偏好 180，未知按 90）。"""
    return int(FRESHNESS_TIERS.get(str(kind or "").strip().lower(),
                                   FRESHNESS_DEFAULT_DAYS))


def checked_date(last_confirmed_at: Any = "") -> str:
    """把上次确认时间压成 YYYY-MM-DD；没有/认不出返回空串。"""
    last = _parse_ts(last_confirmed_at)
    return last.astimezone(timezone.utc).strftime("%Y-%m-%d") if last else ""


def freshness_note(last_confirmed_at: Any, kind: Any = "", now: Any = None) -> str:
    """太久没核对时，给模型一句提醒；新鲜则返回空串。"""
    days = age_days(last_confirmed_at, now)
    if days is None:
        return "上次确认时间未知，别当现在的事实说。"
    limit = freshness_days(kind)
    if days > limit:
        checked = checked_date(last_confirmed_at)
        return "核对日期是 %s（已 %d 天，超过 %d 天档），未必还有效，说之前先向对方确认。" % (
            checked or "未知", int(days), limit)
    return ""
