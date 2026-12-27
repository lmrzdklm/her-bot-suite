# -*- coding: utf-8 -*-
"""身份守卫待审申报的只读解析（同一审批入口用）。"""
from __future__ import annotations

import json


def parse_pending(text: str) -> list[dict]:
    items: dict[str, dict] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        pid = rec.get("id")
        if not pid:
            continue
        if rec.get("event"):
            items.setdefault(pid, {}).update(rec)
            items[pid]["status"] = rec.get("status", "pending")
        else:
            items.setdefault(pid, {}).update(rec)
    pending = [x for x in items.values() if x.get("status") == "pending"]
    return sorted(pending, key=lambda x: str(x.get("id") or ""))
