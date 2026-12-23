# -*- coding: utf-8 -*-
"""承诺逾期惩罚翻倍（2026-12-19 借 dsh-emotion-state，可选）。

原实现：承诺逾期一次扣 1 点信任、难过 +0.03，不管逾期第几次都一样。
本模块：按逾期次数 1→2→4→8 翻倍（封顶 8），惩罚随拖延次数升级。

默认只打影子日志（不改状态）；要真执行，设环境变量
DSH_OVERDUE_ESCALATE=on（或 1/true/yes）。设 off 可彻底静默。
"""
from __future__ import annotations

import os

MAX_PENALTY = 8


def penalty(delays, base: int = 1) -> int:
    """逾期第 delays 次的惩罚倍数：1→2→4→8，封顶 MAX_PENALTY。坏输入按 1 次。"""
    try:
        d = max(1, int(delays or 1))
    except (TypeError, ValueError, OverflowError):
        d = 1
    try:
        b = max(1, int(base or 1))
    except (TypeError, ValueError, OverflowError):
        b = 1
    return min(MAX_PENALTY, b * (2 ** (d - 1)))


def mode() -> str:
    """shadow（默认，只打日志）/ on（真执行）/ off（连日志都不打）。"""
    raw = str(os.environ.get("DSH_OVERDUE_ESCALATE", "shadow") or "shadow")
    raw = raw.strip().lower()
    if raw in ("1", "on", "true", "yes", "enable", "enabled"):
        return "on"
    if raw in ("0", "off", "false", "no", "disable", "disabled", "none"):
        return "off"
    return "shadow"


def enabled() -> bool:
    return mode() == "on"


def shadow_enabled() -> bool:
    return mode() == "shadow"


def shadow_line(delays, *, current: int = 1, nudge_current: float = 0.03) -> str:
    """一行影子日志：按现在这样扣 vs 按翻倍扣。"""
    d = max(1, int(delays or 1))
    new_penalty = penalty(d)
    new_nudge = round(float(nudge_current) * new_penalty, 3)
    return ("长程记忆：逾期惩罚 shadow 第%d次逾期 现扣信任%d/难过%.3f → "
            "拟扣信任%d/难过%.3f（%s）" % (
                d, int(current), float(nudge_current),
                new_penalty, new_nudge,
                "已生效" if enabled() else "未生效"))
