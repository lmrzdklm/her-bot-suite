# -*- coding: utf-8 -*-
"""边界账（2026-12-11，借 dsh-emotion-state 的「四本账」之一）。

它把越界分成两路：
- **被动**：碰到了红线（被要求做明确说过不做的事、碰到边界条款）
- **主动**：说了不做，对方还坚持（现在小鱼由 `ledgers.refusals` + `_start_fight` 覆盖）

我们原来只有 refusals 一条路、且不分类。这里补一层**只记账、不改行为**的分类账：
`ledgers.boundaries = [{what, kind, at, dmg}]`（只加新键，不动老键）。

红线（照它）：账要一直挂着，直到兑现或主动承认做不到；闷着被问出来才扣信任。
影子期只写日志，不进 prompt。

开关：DSH_BOUNDARY_LEDGER=0 关（默认开，只记账 + 打日志）。
"""
from __future__ import annotations

import os
import time
from collections.abc import Mapping

ENABLED = os.environ.get("DSH_BOUNDARY_LEDGER", "1") != "0"
MAX_ITEMS = 10          # 只留最近 10 条，别把 state.json 撑大
KINDS = ("passive", "active")

# 关键词分类：命中先看主动（说了不做还坚持），再看被动（红线），都没有就不记
_ACTIVE_WORDS = ("说过不做", "强迫", "还坚持", "硬要", "非要")
_PASSIVE_WORDS = ("红线", "越界", "冒犯", "踩线")

_LOG_AT: dict[str, float] = {}


def classify(why: str) -> str:
    """把打架原因分成 passive / active；分不出来返回空串（比如「拖了三次」是承诺账）。"""
    text = str(why or "")
    if not text:
        return ""
    if any(w in text for w in _ACTIVE_WORDS):
        return "active"
    if any(w in text for w in _PASSIVE_WORDS):
        return "passive"
    return ""


def record(state: dict, why: str, dmg: float = 0, at: float | None = None) -> str:
    """往 state 的 ledgers.boundaries 追加一条（只加字段）。返回记进去的 kind 或空串。"""
    kind = classify(why)
    if not kind or not isinstance(state, dict):
        return ""
    led = state.get("ledgers")
    if not isinstance(led, dict):
        led = {}
        state["ledgers"] = led
    items = led.get("boundaries")
    if not isinstance(items, list):
        items = []
    items.append({"what": str(why)[:40], "kind": kind,
                  "at": float(at if at is not None else time.time()),
                  "dmg": float(dmg or 0)})
    led["boundaries"] = items[-MAX_ITEMS:]
    return kind


def summarise(state: Mapping | None) -> dict:
    """影子日志用：各记了几条、最近一条是什么。"""
    led = (state or {}).get("ledgers") if isinstance(state, Mapping) else {}
    items = (led or {}).get("boundaries") if isinstance(led, Mapping) else []
    items = items if isinstance(items, list) else []
    counts = {k: 0 for k in KINDS}
    for x in items:
        k = str((x or {}).get("kind") or "")
        if k in counts:
            counts[k] += 1
    last = str((items[-1] or {}).get("what") or "") if items else ""
    return {"passive": counts["passive"], "active": counts["active"],
            "total": len(items), "last": last[:20]}


def shadow_line(summary: Mapping) -> str:
    try:
        return "被动=%d 主动=%d 共=%d%s" % (
            int(summary.get("passive", 0)), int(summary.get("active", 0)),
            int(summary.get("total", 0)),
            (" | 最近：" + str(summary.get("last"))) if summary.get("last") else "")
    except Exception:
        return "统计失败"


def should_log(key: str, gap: float = 1800.0, now: float | None = None) -> bool:
    now = time.time() if now is None else float(now)
    last = _LOG_AT.get(key, 0.0)
    if now - last < float(gap):
        return False
    _LOG_AT[key] = now
    return True
