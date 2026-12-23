# -*- coding: utf-8 -*-
"""兴趣「24h 疲劳」：刚提过的话题在排序里降权（学自 dsh-fish，2026-12-03）

用途：state_core._render() 里「最近上心的：…」取 top4。没有疲劳时，累计分最高的
话题会连续很多轮都被摆出来；疲劳让「窗口内刚提过」的话题乘 0.5，少重复提同一件事。

数据里 `last` 表示「这个兴趣上次被提到的时间」，支持：
  - "YYYY-MM-DD"（state_core._bump_interest 写的格式，只有年月日）
  - ISO 8601 字符串（可带 Z / 时区；也兼容 "YYYY/MM/DD"）
  - epoch 秒（int / float，也接受纯数字字符串）
  - datetime / date 对象
日期型（只有年月日）按当天 00:00 本地时间算。所以 **「今天」这个兴趣一定算窗口内**：
现在 - 今天 00:00 < 24h（窗口默认 24h），今天提过的话题稳定打 0.5 折。
（窗口配得比 24h 小时还小时，今天凌晨提的可能按真实小时数出窗——按实际算，不硬拗。）

纯函数、零依赖、不抛异常：解析不出来 / 开关关 / window_hours<=0 都按「不疲劳」(1.0)，
宁可多展示一条旧兴趣，也不因一行脏数据让状态注入崩掉。

开关由 main.py 初始化时调一次 configure(...)，之后 state_core 只读模块级状态。
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import date, datetime, time
from typing import Any

DEFAULT_WINDOW_HOURS = 24.0
FATIGUE_FACTOR = 0.5

_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

# 模块级开关：main.py 初始化时 configure() 覆盖；默认开启 24h（= _conf_schema 默认值）
_ENABLED = True
_WINDOW_HOURS = DEFAULT_WINDOW_HOURS


def configure(enabled: bool = True, window_hours: float = DEFAULT_WINDOW_HOURS) -> None:
    """设置疲劳开关与窗口（小时）。非法值静默回退默认，不抛异常。"""
    global _ENABLED, _WINDOW_HOURS
    try:
        _ENABLED = bool(enabled)
    except Exception:
        _ENABLED = True
    try:
        window = float(window_hours)
        if not math.isfinite(window):
            window = DEFAULT_WINDOW_HOURS
    except Exception:
        window = DEFAULT_WINDOW_HOURS
    _WINDOW_HOURS = window


def _to_naive_local(stamp: datetime) -> datetime | None:
    """转成本地时区的 naive datetime，方便和 datetime.now() 直接相减。"""
    try:
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone().replace(tzinfo=None)
        return stamp
    except Exception:
        try:
            return stamp.replace(tzinfo=None)
        except Exception:
            return None


def _parse_time(value: Any) -> datetime | None:
    """把各种时间表示解析成本地 naive datetime；解析不了返回 None。"""
    try:
        if isinstance(value, datetime):
            return _to_naive_local(value)
        if isinstance(value, date):  # 纯日期 → 当天 00:00 本地时间
            return datetime.combine(value, time.min)
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            if not math.isfinite(float(value)):
                return None
            return _to_naive_local(datetime.fromtimestamp(float(value)))
        text = str(value or "").strip()
        if not text:
            return None
        if _NUMERIC_RE.match(text):
            number = float(text)
            if not math.isfinite(number):
                return None
            return _to_naive_local(datetime.fromtimestamp(number))
        try:
            return _to_naive_local(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except (TypeError, ValueError):
            pass
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
            try:
                return datetime.strptime(text, fmt)
            except (TypeError, ValueError):
                continue
    except Exception:
        return None
    return None


def fatigue_factor(last: Any, now: Any = None, window_hours: float | None = None) -> float:
    """窗口内刚提过 → 0.5；窗口外 / 解析不了 → 1.0。不抛异常。"""
    try:
        window = _WINDOW_HOURS if window_hours is None else float(window_hours)
        if not math.isfinite(window) or window <= 0:
            return 1.0
        now_dt = _parse_time(now) if now is not None else None
        if now_dt is None:
            now_dt = datetime.now()
        last_dt = _parse_time(last)
        if last_dt is None:
            return 1.0
        age_hours = (now_dt - last_dt).total_seconds() / 3600.0
        if age_hours < 0:  # 时间在未来：当刚提过，按窗口内算
            age_hours = 0.0
        return FATIGUE_FACTOR if age_hours < window else 1.0
    except Exception:
        return 1.0


def _score(info: Any) -> float:
    try:
        raw = info.get("score", 0) if isinstance(info, Mapping) else 0
        if isinstance(raw, bool):
            return 0.0
        return float(raw)
    except Exception:
        return 0.0


def rank_interests(interests: Mapping, limit: int = 4, now: Any = None) -> list[tuple[str, Mapping]]:
    """按 score * 疲劳系数 降序取前 limit 个 (topic, info)。

    - 开关关 / window_hours<=0：纯按 score 降序（与旧 _render 行为一致）。
    - 空值、非 Mapping 入参、非 dict 条目：跳过，不崩。
    """
    try:
        if not isinstance(interests, Mapping) or not interests:
            return []
        try:
            cap = int(limit)
        except Exception:
            cap = 4
        if cap <= 0:
            return []
        fatigue_on = bool(_ENABLED) and float(_WINDOW_HOURS) > 0
        rows = []
        for topic, info in interests.items():
            if not isinstance(info, Mapping):
                continue
            base = _score(info)
            weight = base * fatigue_factor(info.get("last"), now=now) if fatigue_on else base
            rows.append((topic, info, weight))
        rows.sort(key=lambda row: row[2], reverse=True)
        return [(topic, info) for topic, info, _w in rows[:cap]]
    except Exception:
        return []
