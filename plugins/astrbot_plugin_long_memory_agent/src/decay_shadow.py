# -*- coding: utf-8 -*-
"""三层温度影子日志 · 2026-12-01 接线（口径 E：只给人看，不参与排序、不改分数）。

背景：`src/decay_bridge.py` 定稿了三层淡忘口径（语义/身体/家），但一直没接线。
这里只做一件事：在回复主链路里把三层温度各打一行日志，方便观察三条曲线是否
互相对冲。**绝不拿温度反推参数、绝不参与排序**（decay_bridge 的硬约束）。

温度尺：`decay_bridge.temperature` 把各层 0~1 强度映射到 0~100，纯展示。
"""
from __future__ import annotations

from .decay_bridge import describe, layer_temperatures, temperature


def three_layer_line(semantic=None, body=None, home=None) -> str:
    """把三层温度拼成一行日志：`semantic=62(温热) body=88(鲜活) home=41(变淡)`。

    没给值的层直接不出现（不拿别层的值顶）；三层都没有返回空串。
    """
    layers = layer_temperatures(strength=semantic, recency=body, home_score=home)
    if not layers:
        return ""
    parts = []
    for name in ("semantic", "body", "home"):
        item = layers.get(name)
        if not item:
            continue
        parts.append("%s=%.0f(%s)" % (name, item["temp"], item["word"]))
    return " ".join(parts)


def summarize(semantic=None, body=None, home=None) -> dict:
    """机器可读版（排查/测试用）：{层: {value, temp, word}}。"""
    return layer_temperatures(strength=semantic, recency=body, home_score=home)


def home_score_from_hit(hit) -> float | None:
    """her_home.recall 的一条约会 → 0~1 分（封顶；score 已经带过 21 天半衰）。"""
    try:
        value = float(hit.get("score") if isinstance(hit, dict) else hit)
    except (TypeError, ValueError):
        return None
    if value != value:  # NaN
        return None
    return max(0.0, min(1.0, value))

