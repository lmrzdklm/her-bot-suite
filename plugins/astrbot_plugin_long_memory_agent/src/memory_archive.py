# -*- coding: utf-8 -*-
"""记忆归档策略（纯逻辑：不 import 插件依赖、不碰数据库、不抛异常）。

背景（2026-12-04）：云端记忆容量 458%（账本 5492/1200、摘要 8357/2000）一直触发
critical；但容量闸只做 roll_up（合并），被合并的旧摘要和从没被想起的旧账本条目
仍然按 active 计数——**闸自己的动作永远降不下来**，critical 会一直响。

这里的定义：
  * **冷归档（cold）** = ``status='cold'``：行还留在库里、body/value 不清空，只是
    不再自动注入（每轮语义注入/账本注入都不含 cold）、不再计入容量；bot 的 memory
    工具（显式 recall）、关键词/语义检索、面板、导出仍能把它拉回来。
  * **遗忘（forget）** = ``status='archived'`` + 清修订的墓碑语义；**invalid** 是彻底作废。
    两者都不在本模块里做，本模块只管 cold。

所以归档是「冷存储」，不是删除；本模块只决定「哪些算旧、哪些该动、归档后怎么记账」，
真正执行的是 ``storage.archive_consumed_summaries`` / ``storage.archive_stale_catalog_entries``。
"""
from __future__ import annotations
from .common import to_float as _to_float, to_int as _to_int

import datetime as _dt

# 默认窗口：摘要 14 天（L1/L2 早已被上层摘要消费掉，留两周原文足够鲜）；
# 账本 30 天（事实不是冗余，留得久一点，且还要看重要性/回想次数）。
DEFAULT_SUMMARY_KEEP_DAYS = 14
DEFAULT_CATALOG_KEEP_DAYS = 30
DEFAULT_BATCH = 500
DEFAULT_CATALOG_IMPORTANCE = 0.6
MIN_KEEP_DAYS = 1
MAX_KEEP_DAYS = 3650
MIN_BATCH = 20
MAX_BATCH = 2000
_ACTIVE_LEVELS = ("compact", "critical")
_ISO_FMT = "%Y-%m-%dT%H:%M:%S+00:00"






def _clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def keep_days(value, default: int = DEFAULT_CATALOG_KEEP_DAYS) -> int:
    """归档窗口天数（坏输入/越界都规整到 1..3650）。"""
    return _clamp_int(_to_int(value, default), MIN_KEEP_DAYS, MAX_KEEP_DAYS)


def batch_size(value, default: int = DEFAULT_BATCH) -> int:
    """单次归档上限（避免一次心跳里改几千行把库锁住）。"""
    return _clamp_int(_to_int(value, default), MIN_BATCH, MAX_BATCH)


def importance_max(value, default: float = DEFAULT_CATALOG_IMPORTANCE) -> float:
    """账本归档的重要性上限：只有「不重要」的旧条目才会被归档（0..1）。"""
    raw = _to_float(value, default)
    if raw != raw:  # NaN
        raw = default
    return max(0.0, min(1.0, raw))


def parse_now(value=None) -> _dt.datetime:
    """解析「现在」：None/坏输入用 UTC 当前时刻；认 ISO 串/aware datetime。"""
    if isinstance(value, _dt.datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            moment = _dt.datetime.fromisoformat(text)
        except ValueError:
            moment = _dt.datetime.now(_dt.timezone.utc)
    else:
        moment = _dt.datetime.now(_dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    return moment.astimezone(_dt.timezone.utc)


def cutoff_iso(now=None, days: int = DEFAULT_CATALOG_KEEP_DAYS) -> str:
    """返回「早于它就算旧」的 UTC ISO 串（和库里 created_at/updated_at 同格式）。

    月份补零、固定 +00:00，保证字符串比较等价于时间比较。
    """
    span = keep_days(days, DEFAULT_CATALOG_KEEP_DAYS)
    moment = parse_now(now) - _dt.timedelta(days=span)
    return moment.strftime(_ISO_FMT)


def archive_actions(level) -> list:
    """按容量档位给出本轮要做的归档动作：只有 compact/critical 才动。

    返回列表，元素是 ``"summaries"`` / ``"catalog"``；ok/warn/未知档位一律空列表
    （告警≠动数据：warn 只让主人知道，别悄悄归档）。
    """
    name = str(level or "").strip().lower()
    if name not in _ACTIVE_LEVELS:
        return []
    return ["summaries", "catalog"]


def log_line(*, summaries_before: int, summaries_after: int,
             catalog_before: int, catalog_after: int,
             summary_keep_days: int, catalog_keep_days: int) -> str:
    """归档后的一行账（只描述「归档成冷存储」，绝不说删除）。"""
    def _delta(before: int, after: int) -> int:
        return max(0, _to_int(before, 0) - _to_int(after, 0))

    return ("长程记忆：记忆冷归档 摘要 %d→%d（-%d，>%d 天且已被上层摘要消费）、"
            "账本 %d→%d（-%d，>%d 天低重要性且从未被想起）；cold 只是退出自动注入，"
            "内容保留、显式检索可拉回" % (
                _to_int(summaries_before, 0), _to_int(summaries_after, 0),
                _delta(summaries_before, summaries_after),
                keep_days(summary_keep_days, DEFAULT_SUMMARY_KEEP_DAYS),
                _to_int(catalog_before, 0), _to_int(catalog_after, 0),
                _delta(catalog_before, catalog_after),
                keep_days(catalog_keep_days, DEFAULT_CATALOG_KEEP_DAYS)))
