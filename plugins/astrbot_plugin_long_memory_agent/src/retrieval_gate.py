# -*- coding: utf-8 -*-
"""检索前一致性闸 + 命中回查（2026-12-19 借 AgentSoul 的 ECHO 口径）。

- check_index(index_count, current_count)：检索前核对索引行数与现行消息行数；
  差值 > 容差时报警（只打日志、不改检索结果，先影子跑）。
- verify_hits(hits, current_revision_by_id)：命中结果按 message_id 回查现行 revision，
  原文已漂移（revision 不一致）的命中丢掉并计数。
纯函数，坏输入不抛异常。
"""
from __future__ import annotations


def check_index(index_count: int, current_count: int, tolerance: int = 0) -> dict:
    try:
        idx = max(0, int(index_count))
    except (TypeError, ValueError):
        idx = 0
    try:
        cur = max(0, int(current_count))
    except (TypeError, ValueError):
        cur = 0
    try:
        tol = max(0, int(tolerance))
    except (TypeError, ValueError):
        tol = 0
    delta = idx - cur
    return {"ok": abs(delta) <= tol, "index": idx, "current": cur,
            "delta": delta, "tolerance": tol}


def verify_hits(hits, current_revision_by_id) -> tuple[list, list]:
    """返回 (保留的命中, 被丢掉的命中)。没有任何现行 revision 的也丢。"""
    rev = current_revision_by_id if isinstance(current_revision_by_id, dict) else {}
    kept, dropped = [], []
    for h in hits or []:
        mid = str(getattr(h, "message_id", "") or "")
        rid = str(getattr(h, "revision_id", "") or "")
        cur = str(rev.get(mid, "") or "")
        if mid and cur and rid == cur:
            kept.append(h)
        else:
            dropped.append(h)
    return kept, dropped
