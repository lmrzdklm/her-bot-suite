# -*- coding: utf-8 -*-
"""长期评价两维（好感 + 态度）· 2026-12-01

机制参考 astrbot_plugin_human_like_personality 的 `core/rating.py`（该仓无 LICENSE，
只看机制、不拷代码），按我们的口径重写为纯函数：

- **两维独立**，0~100、默认 50。允许背离：好感高 + 态度冷（喜欢但怕被拒）、
  好感低 + 态度热（讨厌但对方脸皮厚，能随便损）。
- **小步 EMA**：单次互动只向长期目标靠近一点点，越接近两端越不动
  （50 分夸一句约 +1，90 分夸一句才 +0.2）。夸十次大概 50→59，夸五十次才到 86。
- **归因**：被喜欢的人凶 → 自责（几乎不掉）；被不喜欢的人凶 → 评价往 10 掉；
  说不清 → 小掉一点。
- **漂移**：久不联系向中回归、但不归到 50（90 最多回落到 80、36 最多涨到 43）。
- **相关性折扣**：direct=1.0 / mention=0.5 / about=0.3 / unrelated=0。

纯函数：不读盘、不联网、不调模型，方便单测和影子接线。
"""
from __future__ import annotations

DEFAULT = 50.0
HIGH = 60.0        # 好感 >= HIGH：被责怪 → 自责
LOW = 40.0         # 好感 <= LOW：被责怪 → 评价降低

# 长期评价的步长：越小越稳。改这里就能调「多久才被一两句话打动」。
PRAISE_A_ALPHA = 0.020      # 好感向 100 靠近 2%
PRAISE_T_ALPHA = 0.012      # 态度向 80 靠近 1.2%（态度更钝）
SCOLD_SELF_ALPHA = 0.008    # 喜欢的人凶她：怪自己，评价几乎不动
SCOLD_OTHER_ALPHA = 0.020   # 不喜欢的人凶她：评价往 10 掉
SCOLD_MID_ALPHA = 0.012     # 说不清：小掉一点

# 相关性折扣：这句话是冲她说的，还是只是提到了她
RELEVANCE_WEIGHT = {
    "direct": 1.0,      # 私聊 / @她 / 回她
    "mention": 0.5,     # 群里顺带参与、不算冲她说
    "about": 0.3,       # 议论她（第三人称）
    "unrelated": 0.0,   # 跟她无关
}
DRIFT_STEP_DAYS = 7.0       # 这么久不联系走一步漂移
DRIFT_MAX_STEPS = 12        # 最多一次补 12 步（约 3 个月）


def clamp(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


def ema(current: float, target: float, alpha: float) -> float:
    """向 target 靠近 alpha 比例。天然饱和：越近目标改得越少。"""
    a = max(0.0, min(1.0, float(alpha)))
    return clamp(float(current) + (float(target) - float(current)) * a)


def relevance_weight(relevance: object) -> float:
    return RELEVANCE_WEIGHT.get(str(relevance or "").strip().lower(), 0.0)


def kind_from_valence(valence: float) -> str:
    """情绪效价 → 评价事件类型；太弱（|v|<0.05）算中性。"""
    try:
        v = float(valence)
    except (TypeError, ValueError):
        return "neutral"
    if v > 0.05:
        return "praise"
    if v < -0.05:
        return "scold"
    return "neutral"


def apply_interaction(affection: float, attitude: float, kind: str,
                      weight: float = 1.0) -> tuple[float, float, str]:
    """把一次「夸 / 责」落到两维上，返回 (新好感, 新态度, 归因)。

    weight 按相关性打折（direct=1 / mention=0.5 / about=0.3 / unrelated=0）。
    单次改动很小（约 0.1~1 分），长期累积才看得出方向。
    """
    a, t = float(affection), float(attitude)
    w = max(0.0, min(1.0, float(weight)))
    if kind == "praise":
        return (
            ema(a, 100.0, PRAISE_A_ALPHA * w),
            ema(t, 80.0, PRAISE_T_ALPHA * w),
            "",
        )
    if kind == "scold":
        if a >= HIGH:
            return (
                ema(a, 70.0, SCOLD_SELF_ALPHA * w),
                ema(t, 45.0, SCOLD_SELF_ALPHA * w),
                "self",
            )
        if a <= LOW:
            return (
                ema(a, 10.0, SCOLD_OTHER_ALPHA * w),
                ema(t, 10.0, SCOLD_OTHER_ALPHA * w),
                "other",
            )
        return (
            ema(a, 30.0, SCOLD_MID_ALPHA * w),
            ema(t, 30.0, SCOLD_MID_ALPHA * w),
            "ambiguous",
        )
    return a, t, ""


def drift_target(value: float) -> float:
    """久不联系后的回归目标（地板/天花板）：向中回归但不归 50。"""
    v = float(value)
    if v > DEFAULT:
        return round(DEFAULT + (v - DEFAULT) * 0.75, 1)   # 90 → 80
    if v < DEFAULT:
        return round(DEFAULT - (DEFAULT - v) * 0.5, 1)    # 36 → 43
    return DEFAULT


def drift_step(value: float, target: float) -> float:
    """向目标靠近 1 点（高向下、低向上）。"""
    v, tg = float(value), float(target)
    if v > tg:
        return round(max(tg, v - 1), 1)
    if v < tg:
        return round(min(tg, v + 1), 1)
    return v


def drift(value: float, days: float) -> float:
    """按「几天没联系」把一维往回归目标推若干步（每 7 天一步，封顶 12 步）。"""
    try:
        elapsed = max(0.0, float(days))
    except (TypeError, ValueError):
        return clamp(value)
    steps = min(DRIFT_MAX_STEPS, int(elapsed // DRIFT_STEP_DAYS))
    out = float(value)
    target = drift_target(out)   # 目标先定死：90 一路回落到 80 就停，不会继续往 50 滑
    for _ in range(steps):
        out = drift_step(out, target)
    return clamp(out)


def describe(affection: float, attitude: float) -> str:
    """两维 → 一句词版（给日志/以后面板看，不报数字）。"""
    a, t = float(affection), float(attitude)
    if a >= 70 and t >= 65:
        return "亲近"
    if a >= 70:
        return "喜欢但端着"
    if a <= 35 and t >= 60:
        return "不喜欢但能聊"
    if a <= 35:
        return "疏远"
    return "一般"


__all__ = [
    "DEFAULT", "HIGH", "LOW",
    "PRAISE_A_ALPHA", "PRAISE_T_ALPHA",
    "SCOLD_SELF_ALPHA", "SCOLD_OTHER_ALPHA", "SCOLD_MID_ALPHA",
    "RELEVANCE_WEIGHT", "DRIFT_STEP_DAYS", "DRIFT_MAX_STEPS",
    "clamp", "ema", "relevance_weight", "kind_from_valence",
    "apply_interaction", "drift_target", "drift_step", "drift", "describe",
]
