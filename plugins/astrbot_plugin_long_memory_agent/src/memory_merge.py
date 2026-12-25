# -*- coding: utf-8 -*-
"""重复旧记忆合并（2026-12-26 借「给长期养的 AI 做减法」：先清废纸再谈摘要）。

底线：不伪造记忆、原话无损。
- 只找「同 scope + 同 kind + 同 subject，且值相同/高度相似」的旧条目；
- 合成值只把原值按时间顺序拼起来（带日期），不改写、不总结生造；
- 原条目全部保留（批准后其余条目 archived，不 DELETE），修订历史可追；
- 必须经 review_gate 主人批准才落库；合并值超长（>1800 字）宁可不提，避免截断丢原文。
纯函数：输入 memory_health_entries 的行，输出 review_gate 能提交的提案。
"""
from __future__ import annotations

import datetime as dt
import re
from difflib import SequenceMatcher
from typing import Any, Iterable, Mapping

from .common import row_get as _row_get

ENABLED = True
DUP_RATIO = 0.90
MAX_MERGED_CHARS = 1800
MAX_GROUPS = 3
MIN_AGE_DAYS = 7

_WS = re.compile(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]+")


def _norm(text: Any) -> str:
    return _WS.sub("", str(text or "").lower())


def _entry(row: Any) -> dict[str, Any]:
    return {
        "entry_id": str(_row_get(row, "entry_id", "") or ""),
        "scope_id": str(_row_get(row, "scope_id", "") or ""),
        "kind": str(_row_get(row, "kind", "") or "").lower(),
        "subject": str(_row_get(row, "subject", "") or ""),
        "value": str(_row_get(row, "value", "") or ""),
        "updated_at": str(_row_get(row, "updated_at", "") or ""),
    }


def _parse_ts(text: Any) -> dt.datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        moment = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = dt.datetime.fromisoformat(raw[:10] + "T00:00:00+00:00")
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment


def _date_label(text: Any) -> str:
    moment = _parse_ts(text)
    return moment.strftime("%Y-%m-%d") if moment else str(text or "")[:10]


def _pair_similar(a: str, b: str, ratio: float = DUP_RATIO) -> bool:
    va, vb = _norm(a), _norm(b)
    if not va or not vb:
        return False
    if va == vb:
        return True
    if min(len(va), len(vb)) < 8:
        return False
    return SequenceMatcher(None, va, vb).ratio() >= ratio


def _clusters(items: list[dict[str, Any]], ratio: float) -> list[list[dict[str, Any]]]:
    """按新→旧贪心聚簇：值相同/相似的放进同一簇。"""
    clusters: list[list[dict[str, Any]]] = []
    for item in items:
        placed = False
        for cluster in clusters:
            if any(_pair_similar(item["value"], other["value"], ratio) for other in cluster):
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])
    return clusters


def build_merged_value(items: Iterable[Mapping[str, Any]]) -> str | None:
    """把一簇原值按时间旧→新拼成一条，带日期、去重；超长返回 None（不截断丢原文）。"""
    seen: set[str] = set()
    lines: list[str] = []
    ordered = sorted(items, key=lambda x: str(x.get("updated_at") or ""))
    for item in ordered:
        value = " ".join(str(item.get("value") or "").split()).strip()
        key = _norm(value)
        if not value or key in seen:
            continue
        seen.add(key)
        label = _date_label(item.get("updated_at"))
        lines.append("%s：%s" % (label, value) if label else value)
    if not lines:
        return None
    merged = "；".join(lines)
    if len(merged) > MAX_MERGED_CHARS:
        return None
    return merged


def scan(rows: Iterable[Any], *, now: dt.datetime | None = None,
         dup_ratio: float = DUP_RATIO, max_groups: int = MAX_GROUPS,
         min_age_days: int = MIN_AGE_DAYS) -> list[dict[str, Any]]:
    """扫描重复旧条目，返回 memory_merge 提案列表（每簇最多一张票）。"""
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=max(0, int(min_age_days)))
    entries = []
    for row in rows or ():
        item = _entry(row)
        if not (item["entry_id"] and item["subject"] and item["value"]):
            continue
        stamp = _parse_ts(item["updated_at"])
        # 只动旧记录：太新的不合并，避免把刚写的补充揉掉
        if stamp is None or stamp > cutoff:
            continue
        entries.append(item)
    entries.sort(key=lambda e: e["updated_at"], reverse=True)

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in entries:
        key = (item["scope_id"], item["kind"], _norm(item["subject"]))
        groups.setdefault(key, []).append(item)

    proposals: list[dict[str, Any]] = []
    for (_scope, _kind, _norm_subject), group in groups.items():
        if len(group) < 2:
            continue
        for cluster in _clusters(group, dup_ratio):
            if len(cluster) < 2:
                continue
            merged = build_merged_value(cluster)
            if merged is None:
                continue
            keeper = cluster[0]  # 最新一条保留
            originals = [
                {"entry_id": e["entry_id"], "value": e["value"],
                 "updated_at": e["updated_at"]}
                for e in sorted(cluster, key=lambda x: x["updated_at"])
            ]
            proposals.append({
                "type": "memory_merge",
                "source": "memory_merge:duplicate",
                "preview": ("重复旧记忆合并（%d→1）：%s / %s"
                            % (len(cluster), keeper["subject"][:24],
                               merged[:80])),
                "evidence": {
                    "scope_id": keeper["scope_id"],
                    "kind": keeper["kind"],
                    "subject": keeper["subject"],
                    "keep_entry_id": keeper["entry_id"],
                    "entry_ids": [e["entry_id"] for e in cluster[1:]],
                    "merged_value": merged,
                    "originals": originals,
                    "reason": "duplicate_merge",
                },
            })
            if len(proposals) >= max_groups:
                return proposals
    return proposals


def summary_line(proposals: Iterable[Mapping[str, Any]]) -> str:
    items = list(proposals or [])
    if not items:
        return "长程记忆：重复记忆合并扫描 0 组（旧记录里没有可合并的重复）"
    return "长程记忆：重复记忆合并扫描 %d 组待审" % len(items)
