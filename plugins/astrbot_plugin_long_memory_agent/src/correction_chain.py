# -*- coding: utf-8 -*-
"""受控纠错链（2026-12-26 借 ProjectViVY 第7集）。

流程：查回原话 → 提出修订 → 主人审批 → 新内容生效 + 旧内容退出注入 + 修订审计。
- 这里只放纯函数：证据整理、预览、差异，不读写库。
- 真正的落库、审批闸门在 main.py / review_gate / storage。
"""
from __future__ import annotations

from typing import Any

MAX_SOURCES = 3
MAX_SOURCE_CHARS = 120


def _clip(value: Any, limit: int = MAX_SOURCE_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def build_preview(old_subject: Any, old_value: Any,
                  new_subject: Any, new_value: Any, reason: Any = "") -> str:
    """给 /longmem review 列表看的短摘要。"""
    old_s = _clip(old_subject, 40)
    old_v = _clip(old_value, 50)
    new_s = _clip(new_subject, 40)
    new_v = _clip(new_value, 50)
    parts = []
    if new_s and new_s != old_s:
        parts.append("标题：%s → %s" % (old_s, new_s))
    if new_v and new_v != old_v:
        parts.append("内容：%s → %s" % (old_v, new_v))
    head = "纠正记忆 %s" % ("；".join(parts) if parts else "无变化")
    reason_text = _clip(reason, 60)
    if reason_text:
        head += "；理由：%s" % reason_text
    return head[:220]


def source_lines(messages: Any, limit: int = MAX_SOURCES) -> list[str]:
    """把证据消息整理成「谁/什么时候：原文」短行。"""
    out: list[str] = []
    for item in list(messages or [])[: max(1, int(limit))]:
        if isinstance(item, dict):
            sender = str(item.get("sender_name") or item.get("sender_id") or "")
            when = str(item.get("occurred_at") or "")[:16]
            text = _clip(item.get("text"), MAX_SOURCE_CHARS)
        else:
            sender, when, text = "", "", _clip(item)
        if not text:
            continue
        prefix = " ".join(part for part in (sender, when) if part)
        out.append(("%s：%s" % (prefix, text)) if prefix else text)
    return out


def build_evidence(old_row: dict[str, Any], new_subject: Any,
                   new_value: Any, reason: Any, messages: Any) -> dict[str, Any]:
    """整理进审阅单 payload 的完整纠错依据。"""
    old_subject = str(old_row.get("subject") or "")
    old_value = str(old_row.get("value") or "")
    new_s = str(new_subject or "").strip()
    new_v = str(new_value or "").strip()
    return {
        "entry_id": str(old_row.get("entry_id") or ""),
        "scope_id": str(old_row.get("scope_id") or ""),
        "memory_id": str(old_row.get("memory_id") or ""),
        "old_subject": old_subject,
        "old_value": old_value,
        "subject": new_s,
        "value": new_v,
        "reason": _clip(reason, 200),
        "sources": source_lines(messages),
    }
