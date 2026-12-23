# -*- coding: utf-8 -*-
"""组合情绪（2026-12-11，借 dsh-emotion-state v0.10.3 的思路）。

它的 10 组组合（吃醋+难过=嫉妒 / 担心+难过=心疼 …）**只决定语气与驱动力、不给名字**：
一旦让模型把「我嫉妒了」念出来，就变成台词。我们把这条搬到小鱼：

- 输入：9 根情绪（0..1）+ trust（0..100）+ intimacy（-1..1）
- 输出：最多 2 组「现在的语气方向」，注入时只给方向词，**不给情绪名**
- 影子期只打日志（日志里可以写名字，回复里不许）
- 红线（照抄它的第 1 条设计红线）：组合只影响语气，不许被念出来

纯函数：不碰 DB、不碰 prompt、不改状态。
开关：DSH_EMOTION_COMBO=0 整体关（默认开，但只影响日志）。
"""
from __future__ import annotations
from .common import to_num as _num

import os
import time
from collections.abc import Mapping

ENABLED = os.environ.get("DSH_EMOTION_COMBO", "1") != "0"
THRESHOLD = 0.35     # 两组驱动情绪都到这个值才算成立
TRUST_FLOOR = 0.7    # 用「信任」当驱动的那几组（甜/撒娇）还要信任够高才算，否则一有难过就撒娇
MAX_COMBO = 2        # 一次最多给两种语气方向

# name, (驱动A, 是否用信任代替), (驱动B, 是否用信任代替), 语气方向（不含情绪名）
COMBOS = (
    ("jealousy", ("jealous", False), ("sad", False), "问话多一点试探，语气偏冲"),
    ("tenderness", ("worry", False), ("sad", False), "说话软下来，护着对方"),
    ("grievance", ("sad", False), ("angry", False), "带点不服气，话变短"),
    ("sweet", ("trust", True), ("happy", False), "语气轻快黏人，愿意多待一会儿"),
    ("coax", ("trust", True), ("sad", False), "服软求关注，可以耍点小性儿"),
    ("irritability", ("tired", False), ("angry", False), "没耐心，句子短，别多说"),
    ("numb", ("tired", False), ("gloomy", False), "话少、反应平淡，不带情绪"),
    ("energized", ("happy", False), ("curious", False), "主动、来劲、话题往外扩"),
    ("sulk", ("angry", False), ("jealous", False), "赌气，冷一点，不马上认输"),
    ("restless", ("pressure", "proxy"), ("worry", False), "坐不住、催进度、话赶话"),
)

_LOG_AT: dict[str, float] = {}




def _clamp01(value) -> float:
    return max(0.0, min(1.0, _num(value, 0.0)))


def _drive(emotions: Mapping, key: str, use_trust: bool, trust: float,
           pressure: float) -> float:
    """取一维驱动值：情绪 / 信任（0-100 归一）/ 压力代理（担心+累 合成）。"""
    if key == "pressure":
        return _clamp01(pressure)
    if use_trust:
        return _clamp01((_num(trust, 55.0) / 100.0))
    return _clamp01((emotions or {}).get(key, 0.0))


def compose(emotions: Mapping, trust: float = 55.0,
            threshold: float = THRESHOLD, limit: int = MAX_COMBO) -> list[dict]:
    """算这一轮成立的组合情绪 → [{name, value, tone}]，按强度降序、最多 limit 条。"""
    emo = emotions or {}
    trust_norm = _clamp01(_num(trust, 55.0) / 100.0)
    pressure = _clamp01(0.6 * _clamp01(emo.get("worry", 0.0))
                        + 0.4 * _clamp01(emo.get("tired", 0.0)))
    out: list[dict] = []
    for name, drive_a, drive_b, tone in COMBOS:
        # 信任驱动的组合加一道门槛：信任不到 0.7 不算（否则「55 信任+一点难过」天天撒娇）
        if (drive_a[1] is True or drive_b[1] is True) and trust_norm < TRUST_FLOOR:
            continue
        a = _drive(emo, drive_a[0], bool(drive_a[1]), trust, pressure)
        b = _drive(emo, drive_b[0], bool(drive_b[1]), trust, pressure)
        value = min(a, b)  # 两维都得有，才不是单根情绪的错觉
        if value + 1e-9 < threshold:
            continue
        out.append({"name": name, "value": round(value, 3), "tone": tone})
    out.sort(key=lambda x: (-x["value"], x["name"]))
    return out[:max(1, int(limit))]


# 2026-12-14（借叶の尘「三插件更新」）：数值做底、语义修正做面。
# 强度分五档：轻微 / 有点 / 无前缀 / 很 / 非常；两条组合并存＝混合语气（不念情绪名）。
INTENSITY = ((0.45, "微微"), (0.60, "有点"), (0.80, ""), (0.92, "很"), (9.99, "非常"))


def intensity_of(value) -> str:
    """0..1 的驱动强度 → 强度词（空串＝无前缀）。"""
    v = _clamp01(value)
    for edge, word in INTENSITY:
        if v < edge:
            return word
    return "非常"


def render_hint(combos: list[dict]) -> str:
    """注入用：只给语气方向，**不出现情绪名**（红线 1）。空列表 → 空串。

    2026-12-14 起每条带强度（来自数值）；两条并存即混合语气。
    """
    parts: list[str] = []
    for c in (combos or []):
        tone = str(c.get("tone") or "").strip()
        if not tone:
            continue
        word = intensity_of(c.get("value", 0.0))
        parts.append(("%s%s" % (word, tone)) if word else tone)
    if not parts:
        return ""
    if len(parts) == 1:
        return "现在的语气：" + parts[0] + "。"
    return "现在的语气：" + parts[0] + "；另外" + parts[1] + "。"


def shadow_line(combos: list[dict]) -> str:
    """影子日志用：可以写名字（日志不进模型）。"""
    if not combos:
        return "无"
    return " ".join("%s=%.2f" % (c["name"], c["value"]) for c in combos)


def should_log(key: str, gap: float = 600.0, now: float | None = None) -> bool:
    """节流：同一 key 至少隔 gap 秒才打一次（影子日志别刷屏）。"""
    now = time.time() if now is None else float(now)
    last = _LOG_AT.get(key, 0.0)
    if now - last < float(gap):
        return False
    _LOG_AT[key] = now
    return True
