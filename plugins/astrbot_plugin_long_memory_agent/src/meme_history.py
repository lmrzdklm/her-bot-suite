# -*- coding: utf-8 -*-
"""表情包投递记录只读桥：从 meme_manager 的 delivery_history.json 取最近用过的表情。

2026-12-27 表情包联动：meme_manager 把每次确认发送的表情按会话记进
``<astrbot_data>/plugin_data/meme_manager/delivery_history.json``。
长程记忆只读这个文件，把当前会话最近用过的表情类别/指纹带进上下文，
让她记得自己发过什么、别老发同一类。文件缺失/损坏一律返回 []。
"""
from __future__ import annotations

import json
from pathlib import Path

_REL = Path("plugin_data") / "meme_manager" / "delivery_history.json"


def read_recent(data_root: str | Path, origin: str = "", *, limit: int = 5) -> list[dict]:
    try:
        raw = json.loads((Path(data_root) / _REL).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    sessions = raw.get("sessions") if isinstance(raw, dict) else None
    if not isinstance(sessions, dict):
        return []
    entries = []
    if origin and origin in sessions:
        pool = [(origin, sessions.get(origin))]
    else:
        pool = list(sessions.items())
    for key, entry in pool:
        if not isinstance(entry, dict):
            continue
        saved_at = str(entry.get("saved_at") or "")
        for item in entry.get("records") or []:
            if not isinstance(item, dict):
                continue
            entries.append({
                "topic": str(key)[-40:],
                "category": str(item.get("category") or "")[:20],
                "candidate_id": str(item.get("candidate_id") or "")[:40],
                "content_sha256": str(item.get("content_sha256") or "")[:16],
                "saved_at": saved_at,
            })
    entries.sort(key=lambda item: item.get("saved_at") or "", reverse=True)
    return entries[: max(1, min(int(limit or 5), 20))]
