# -*- coding: utf-8 -*-
"""人物档案的「读时聚合」：top3 + 440 字上限 + 兴趣 14 天半衰（2026-12-01）

学自 dsh-fish 的两条机制：
  ① 兴趣 14 天半衰：一条了解越久没被更新，权重按 0.5^(age/14) 衰减；
  ② 人物档案读时聚合 top3、总量 440 字封顶——档案攒多了不该整块塞进上下文。

档案里的 point 形如 `"习惯:说话带反问和吐槽:4"`（类别:内容:权重 3–5）。
没有单条时间戳，用档案的 `last_known` 当"最近更新"的代理（同一个人整体越久没聊越淡）。
纯函数、无 IO、无副作用；调用方拿不到 last_known 时按不衰减处理（宁可多留）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_LIMIT = 3
DEFAULT_MAX_CHARS = 440
DEFAULT_HALF_LIFE_DAYS = 14.0
MIN_EFFECTIVE_WEIGHT = 1.0  # 衰减地板：多旧的了解也不会掉到 1 以下（别把老印象清零）


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def age_days(last_known: Any, now: datetime | None = None) -> float:
    """距上次更新过了多少天（解析不出来按 0 天处理）。"""
    stamp = _parse_time(last_known)
    if stamp is None:
        return 0.0
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    try:
        return max(0.0, (ref - stamp).total_seconds() / 86400.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def decay_factor(days: float, half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """0.5^(days/half_life)：14 天正好一半，28 天四分之一。"""
    try:
        age = max(0.0, float(days))
        half_life = float(half_life_days)
    except (TypeError, ValueError):
        return 1.0
    if half_life <= 0:
        return 1.0
    return float(0.5 ** (age / half_life))


def parse_point(raw: Any) -> dict[str, Any] | None:
    """把 `"类别:内容:权重"` 拆开；拆不开的整条当内容（权重 0）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    parts = text.split(":")
    weight = 0.0
    if len(parts) >= 3:
        try:
            weight = float(parts[-1].strip())
            body = ":".join(parts[1:-1]).strip()
            kind = parts[0].strip()
            if not body:
                return {"kind": "", "body": text, "weight": 0.0}
            return {"kind": kind, "body": body, "weight": weight}
        except (TypeError, ValueError):
            pass
    if len(parts) == 2:
        return {"kind": parts[0].strip(), "body": parts[1].strip() or text, "weight": 0.0}
    return {"kind": "", "body": text, "weight": 0.0}


def effective_weight(point: Mapping[str, Any], factor: float) -> float:
    """衰减后的排序权重（有地板，任何了解都不会被清零）。"""
    try:
        base = float(point.get("weight") or 0.0)
    except (TypeError, ValueError):
        base = 0.0
    if base <= 0:
        base = 1.0  # 没权重字段的当成最低档，别直接扔
    try:
        decayed = base * float(factor)
    except (TypeError, ValueError):
        decayed = base
    return max(MIN_EFFECTIVE_WEIGHT, decayed)


def select_points(points: Iterable[Any], limit: int = DEFAULT_LIMIT,
                  max_chars: int = DEFAULT_MAX_CHARS, last_known: Any = "",
                  now: datetime | None = None,
                  half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> tuple[list[str], int]:
    """读时聚合：按权重取 top-N，总字数受「兴趣半衰」收缩后的预算约束。

    档案越久没更新（14 天半衰），预算越紧：`0 天=满额 / 14 天=一半 / 28 天=四分之一`。
    返回 (选中的原始 point 字符串列表, 被丢掉的条数)。
    """
    try:
        cap_n = max(0, int(limit))
        cap_chars = max(0, int(max_chars))
    except (TypeError, ValueError):
        return [], 0
    raw_points = [str(item).strip() for item in points or () if str(item or "").strip()]
    parsed: list[tuple[int, str, float]] = []
    factor = decay_factor(age_days(last_known, now), half_life_days)
    # 兴趣半衰不参与单条排序（同一份档案所有 point 共享同一个衰减系数，乘了等于没乘），
    # 而是**收缩总字数预算**：14 天没更新的档案预算减半、28 天剩四分之一（地板 120 字）。
    # 排序仍按 point 自带权重（3–5），同权重保持写入顺序。
    capped_chars = max(120, int(round(cap_chars * (0.5 + 0.5 * factor))))
    seen: set[str] = set()
    for index, text in enumerate(raw_points):
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        item = parse_point(text)
        if item is None:
            continue
        parsed.append((index, text, effective_weight(item, factor)))
    # 权重高的在前；同权重保持原顺序（档案本来就是按权重写入的）
    parsed.sort(key=lambda entry: (-entry[2], entry[0]))
    chosen: list[str] = []
    used = 0
    for _index, text, _weight in parsed:
        if len(chosen) >= cap_n:
            break
        if used + len(text) > capped_chars and chosen:
            break
        chosen.append(text)
        used += len(text)
    dropped = len(raw_points) - len(chosen)
    return chosen, dropped
