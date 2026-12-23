# -*- coding: utf-8 -*-
"""每板块 Top-N 冷启动入口（2026-12-11，借《如何让你的AI变成人》第 7 期）。

讲者做法：换框/冷启动时只读「各板块前 5 名」当入口，不铺全量。
我们的对应：build() 的 catalog 是单池按强度取 24 条，冷启动和日常一个取法，
fact/topic 这类大板块会把额度吃光，关系/规则/决定反而进不来。

纯函数：只算「若开，会多注入几条/几个字」，不查库、不改 prompt。
回滚：cold_start_topn_shadow=false / cold_start_topn=0。
"""
from __future__ import annotations

import datetime as _dt
from collections.abc import Iterable, Mapping, Sequence

KINDS = ("fact", "preference", "relationship", "rule", "decision", "task",
         "conflict", "topic", "joke")  # 与 memory_ledger._ALLOWED_KINDS 同口径
DEFAULT_TOP_N = 5      # 影子期按「假如开 5 条」估算
DEFAULT_GAP_HOURS = 6.0
VALUE_PREVIEW = 60     # 估算字数时正文最多算多少字


def gap_hours(last, now: _dt.datetime | None = None) -> float | None:
    """距上一条消息多少小时；拿不到时间返回 None（调用方按冷启动处理）。"""
    if last is None:
        return None
    at = last if isinstance(last, _dt.datetime) else None
    if at is None:
        return None
    base = now or (_dt.datetime.now(at.tzinfo) if at.tzinfo else _dt.datetime.now())
    try:
        if base.tzinfo is None and at.tzinfo is not None:
            base = base.replace(tzinfo=at.tzinfo)
        if at.tzinfo is None and base.tzinfo is not None:
            at = at.replace(tzinfo=base.tzinfo)
        return max(0.0, (base - at).total_seconds() / 3600.0)
    except (TypeError, ValueError):
        return None


def triggered(hours: float | None, threshold: float = DEFAULT_GAP_HOURS) -> bool:
    """够久没说话就算冷启动；时间拿不到也按冷启动（fail-open，宁可多给入口）。"""
    if hours is None:
        return True
    try:
        return float(hours) >= float(threshold)
    except (TypeError, ValueError):
        return True


def merge(per_kind: Mapping[str, Sequence[Mapping]],
          existing_ids: Iterable[str] = ()) -> dict:
    """按板块取到的新条目，去掉已经在常驻注入里的，估算会多花的字数。

    返回 {rows, chars, by_kind, kinds}：
      rows    会新增的条目（dict: entry_id/kind/subject/value）
      chars   估多花的字数（标题 + 正文前 60 字）
      by_kind 各板块新增条数
    """
    have = {str(x) for x in (existing_ids or ()) if x}
    rows: list[dict] = []
    by_kind: dict[str, int] = {}
    chars = 0
    for kind in sorted(per_kind):
        for raw in per_kind.get(kind) or ():
            eid = str(raw.get("entry_id") or "")
            if not eid or eid in have:
                continue
            subject = str(raw.get("subject") or "").strip()
            value = str(raw.get("value") or "").strip()
            rows.append({"entry_id": eid, "kind": kind, "subject": subject,
                         "value": value})
            by_kind[kind] = by_kind.get(kind, 0) + 1
            chars += len(subject) + min(len(value), VALUE_PREVIEW)
    return {"rows": rows, "chars": chars, "by_kind": by_kind,
            "kinds": len(by_kind)}


def shadow_summary(stats: Mapping) -> str:
    """一行日志：这次算不算冷启动、会多注入几条/几个字、板块分布。"""
    try:
        hours = stats.get("hours")
        gap = "未知" if hours is None else ("%.1fh" % float(hours))
        by_kind = ",".join("%s:%d" % (k, int(v))
                           for k, v in dict(stats.get("by_kind") or {}).items())
        return ("触发=%s 间隔=%s 多注入=%d 字数=%d 板块=%s" % (
            "是" if stats.get("triggered") else "否", gap,
            int(stats.get("rows_count", 0)), int(stats.get("chars", 0)),
            by_kind or "无"))
    except Exception:  # 影子日志绝不影响注入
        return "统计失败"
