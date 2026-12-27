# -*- coding: utf-8 -*-
"""memewiki 梗库注入桥：把当前消息里出现的梗直接带进上下文。

2026-12-27 联动：长程记忆只读 memewiki 的 ``memes.db``（不写对方数据），
按「标题出现在这句话里」匹配最多 2 条，把简短释义交给注入流程当素材。
没有库/坏库/查询异常一律返回 []，不影响正常注入。
"""
from __future__ import annotations

import os
import sqlite3

_MAX_ITEMS = 2
_SUMMARY_CHARS = 160


def lookup(text: str, db_path: str | os.PathLike, *, limit: int = _MAX_ITEMS) -> list[dict]:
    text = str(text or "")
    path = os.fspath(db_path) if db_path else ""
    if not text.strip() or not path or not os.path.exists(path):
        return []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2.0)
    except Exception:  # noqa: BLE001
        return []
    try:
        rows = conn.execute(
            "SELECT title, summary FROM memes "
            "WHERE length(title) >= 2 AND instr(?, title) > 0",
            (text,),
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    rows = sorted(rows, key=lambda row: len(str(row[0] or "")), reverse=True)
    out = []
    for title, summary in rows[: max(1, min(int(limit or _MAX_ITEMS), 5))]:
        out.append({
            "term": str(title or "")[:40],
            "meaning": str(summary or "").strip().replace("\n", " ")[:_SUMMARY_CHARS],
        })
    return out
