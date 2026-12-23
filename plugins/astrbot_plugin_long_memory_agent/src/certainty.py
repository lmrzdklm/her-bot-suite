# -*- coding: utf-8 -*-
"""置信三档（certainty tiers）：把「这条记忆有多确定」说成人能听懂的三档。

来源与取舍（2026-12-03，主人拍板的 P0，借 human_like 的置信三档 + 不确定先问）：
- 事实/偏好在注入时带「确定 / 大概 / 听说」三档；低档不许当事实说。
- 档位只按 `confidence`（REAL 0~1）划，不改表结构、不改查询：
    >= 0.75 → 确定；>= 0.5 → 大概；其余 → 听说。
  实测分布：observed 多在 0.8/0.9，inferred 0.6~0.8。
- 坏值/None → 「大概」：宁可用不确定语气，也不猜成「确定」。

纯函数、零第三方依赖、任何输入都不抛异常（调用方不必再包 try）。
"""

from __future__ import annotations

from typing import Any

TIER_SURE = "确定"
TIER_MAYBE = "大概"
TIER_HEARD = "听说"

SURE_AT = 0.75      # >= 0.75 当事实说
MAYBE_AT = 0.5      # >= 0.5 说「好像」；更低只能说是听来的

_INF = float("inf")

# 注入说明（<= 100 字）：三档怎么用、低档怎么说、缺信息怎么办
_NOTE = (
    "tier=置信三档：确定=可以当事实说；大概=用「好像/我记得」这种不确定语气；"
    "听说=必须说清是听来的，别当自己亲历。缺关键信息就反问，别编。"
)


def _as_float(value: Any) -> float | None:
    """宽松转 float；bool / None / 坏串 / 非数字一律 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def tier(confidence: Any) -> str:
    """confidence -> 「确定」/「大概」/「听说」；坏值/None 落到「大概」。

    边界：0.75 -> 确定；0.7499 -> 大概；0.5 -> 大概；0.4999 -> 听说。
    """
    try:
        value = _as_float(confidence)
        if value is None or value != value or value in (_INF, -_INF):
            return TIER_MAYBE          # NaN / inf / 坏值：不猜「确定」
        if value >= SURE_AT:
            return TIER_SURE
        if value >= MAYBE_AT:
            return TIER_MAYBE
        return TIER_HEARD
    except Exception:                  # 理论上到不了；守住「绝不抛」
        return TIER_MAYBE


def note() -> str:
    """注入用的说明（<=100 字，固定文案）；任何时候都返回字符串。"""
    try:
        return _NOTE
    except Exception:                  # pragma: no cover - 常量不会失败
        return ""
