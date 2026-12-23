# -*- coding: utf-8 -*-
"""记忆时间有效性四态（2026-12-14）。

借 DSH-DSHAI `packages/cognition/lib/memory/validity.js`（MIT）的设计，按我们的结构重写。
四态：
  unknown   没有 valid_from / valid_until：老记忆，按"可检索"处理
  not_yet   还没到 valid_from：可以检索到，但**不得当成当前已生效的事实**
  active    在窗口内、且没被取代
  expired   now 已过 valid_until：默认不参与注入
优先级：superseded_by 由调用方先处理（被取代的版本不进注入），到这里只看时间。
边界：valid_from / valid_until 都是闭区间（到期当天仍算有效）。

纯函数：不读库、不写盘、不依赖当前时间（now 必须显式传入或默认取 utc_now 字符串）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

VALIDITY_STATES = ("unknown", "not_yet", "active", "expired")


def parse_ts(value: Any) -> float | None:
    """把 ISO 时间串解析成 epoch 秒；认不出来返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def state_of(valid_from: Any = "", valid_until: Any = "", now: Any = None) -> str:
    """判断一条记忆此刻的有效性状态。两界都空 = unknown。"""
    start = parse_ts(valid_from)
    end = parse_ts(valid_until)
    if start is None and end is None:
        return "unknown"
    cur = parse_ts(now) if now not in (None, "") else datetime.now(timezone.utc).timestamp()
    if cur is None:
        return "unknown"
    if start is not None and cur < start:
        return "not_yet"
    if end is not None and cur > end:
        return "expired"
    return "active"


def allows_inject(state: str) -> bool:
    """能不能进「自动注入」：过期的默认不能；未生效的能检索但调用方可加标注。"""
    return str(state or "") in ("unknown", "active", "not_yet")


def needs_label(state: str) -> bool:
    """未生效/已过期时，注入前该加一句限定。"""
    return str(state or "") in ("not_yet", "expired")


def label_for(state: str) -> str:
    return {"not_yet": "（此条尚未生效）", "expired": "（此条已过期）"}.get(str(state or ""), "")
