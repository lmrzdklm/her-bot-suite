# -*- coding: utf-8 -*-
"""时间锚点人类化（借 human_like_memory 的单条机制，2026-12-03）。

背景（审计 §2.6）：注入里原来全是 ``timeutil.to_text(..., "%m-%d %H:%M")``
的裸时间戳（``10-31 03:12``）。模型对「三周前」和「10-31 03:12」的理解差
很多——旧事容易被当成刚发生。这里给「给人看」的时间统一换成
「刚刚 / 3 分钟前 / 昨天 / 上周 / 3 个月前 / 去年」。

约定：
- 存储仍是 UTC（不动 timeutil 的口径）；本模块只负责**展示**。
- 纯函数、零第三方依赖；解析失败一律回退原样，绝不抛异常。
- 只想拿到旧格式时，调用方直接继续用 ``timeutil.to_text`` 即可。

接口（跨人协作固定，别改签名）::

    humanize(value, now=None) -> str
    humanize_or_raw(value, fmt="%m-%d %H:%M") -> str
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

try:  # 插件内用统一时区基准；离线单测/无插件上下文时退回本机时区
    from . import timeutil as _timeutil
except Exception:  # pragma: no cover - 只可能在非包方式运行时走到
    _timeutil = None


_MINUTE = 60.0
_HOUR = 3600.0
_DAY = 86400.0


def _zone() -> _dt.tzinfo:
    if _timeutil is not None:
        try:
            return _timeutil.zone()
        except Exception:
            pass
    return _dt.datetime.now().astimezone().tzinfo or _dt.timezone.utc


def _now() -> _dt.datetime:
    if _timeutil is not None:
        try:
            return _timeutil.now()
        except Exception:
            pass
    return _dt.datetime.now(_zone())


def _as_aware(value: Any, default_tz: _dt.tzinfo | None = None) -> _dt.datetime | None:
    """尽力把各种输入解析成 aware datetime；解析不了返回 None。

    裸 ISO / naive datetime 按 UTC 处理（和库里「存 UTC」的约定一致）。
    """
    if _timeutil is not None:
        try:
            moment = _timeutil.parse(value)
            if moment is not None:
                return moment
        except Exception:
            pass
    if isinstance(value, _dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=_dt.timezone.utc)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(value), tz=_dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return _dt.datetime.fromtimestamp(float(text), tz=_dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    candidate = text.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        moment = _dt.datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=default_tz or _dt.timezone.utc)
    return moment


def humanize(value: Any, now: Any = None) -> str:
    """UTC 存的任意时间值 → 「刚刚 / N 分钟前 / 昨天 / 上周 / 3 个月前 / 去年」。

    解析失败回退 ``str(value or "")``，永远不抛异常（主链路调用点无 try 也安全）。
    ``now`` 可传 datetime / ISO / epoch；不传用当前本地时间。
    """
    if value is None:
        return ""
    moment = _as_aware(value)
    if moment is None:
        return str(value or "")
    current = _as_aware(now) if now is not None else _now()
    if current is None:
        current = _now()
    try:
        tz = _zone()
        local_now = current.astimezone(tz)
        local_moment = moment.astimezone(tz)
    except Exception:
        local_now, local_moment = current, moment
    delta = (local_now - local_moment).total_seconds()

    # ── 未来（容错：时钟偏差/预置日程都可能出现）──────────────
    if delta <= -60:
        ahead = -delta
        if ahead < _HOUR:
            return "%d 分钟后" % max(1, int(ahead // _MINUTE))
        if local_moment.date() == local_now.date():
            return "%d 小时后" % max(1, int(ahead // _HOUR))
        days = (local_moment.date() - local_now.date()).days
        if days == 1:
            return "明天"
        if days < 30:
            return "%d 天后" % max(1, days)
        return "以后"
    if delta < _MINUTE:
        return "刚刚"
    if delta < _HOUR:
        return "%d 分钟前" % max(1, int(delta // _MINUTE))

    local_today = local_now.date()
    local_day = local_moment.date()
    days = (local_today - local_day).days
    if days == 0:
        # 同一天：小时粒度（「今天 9 点」由 now 对比自然可推）
        return "%d 小时前" % max(1, int(delta // _HOUR))
    if days == 1:
        return "昨天"
    if days < 7:
        return "%d 天前" % days
    if days < 14:
        return "上周"
    if days < 30:
        return "%d 周前" % max(1, days // 7)
    if days < 60:
        return "上个月"
    if days < 365:
        months = max(2, days // 30)
        return "%d 个月前" % months
    if days < 730:
        return "去年"
    return "%d 年前" % max(2, days // 365)


def humanize_or_raw(value: Any, fmt: str = "%m-%d %H:%M") -> str:
    """人类化；解析失败退回旧格式（``timeutil.to_text``，再不行原样返回）。

    这是给 ContextBuilder 的 4 处展示时间用的安全入口：开关打开时走这里，
    关掉时调用方仍直接走 ``timeutil.to_text``，行为零变化。
    """
    try:
        moment = _as_aware(value)
    except Exception:
        moment = None
    if moment is None:
        if _timeutil is not None:
            try:
                return _timeutil.to_text(value, fmt)
            except Exception:
                pass
        return str(value or "")
    try:
        return humanize(moment)
    except Exception:
        pass
    if _timeutil is not None:
        try:
            return _timeutil.to_text(value, fmt)
        except Exception:
            pass
    return str(value or "")
