"""最近消息缓存：让她能主动「翻一下刚才聊了什么」。

缓存是全局的（跨群、跨私聊），但只有被显式查询时才会拿给模型看，
默认不注入，避免把上下文撑爆。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .recall import tokenize
from .store import parse


def _moment(message: dict[str, Any]) -> datetime:
    """取消息时间，坏数据用现在顶替。"""
    return parse(message.get("created_at")) or datetime.now().astimezone()


def line(message: dict[str, Any], now: datetime, limit: int = 160) -> str:
    """把一条消息写成一行。

    Args:
        message: 缓存记录。
        now: 当前时间。
        limit: 正文最多保留多少字。

    Returns:
        例如 ``[10-21 19:20] 群 1128890873 · 阿伟: 今天好累``。
    """
    moment = _moment(message)
    stamp = f"{moment.month:02d}-{moment.day:02d} {moment.hour:02d}:{moment.minute:02d}"
    session = str(message.get("session_name") or "").strip() or "未知会话"
    role = str(message.get("role") or "user")
    sender = str(message.get("sender_name") or "").strip()
    text = " ".join(str(message.get("content") or "").split())
    if len(text) > limit:
        text = text[:limit] + "…"
    if role == "assistant":
        who = "我"
    else:
        who = sender or "有人"
    return f"[{stamp}] {session} · {who}: {text}"


def query(
    messages: list[dict[str, Any]], keyword: str, limit: int, now: datetime
) -> list[dict[str, Any]]:
    """按关键词（或直接按时间）挑最近的聊天记录。

    Args:
        messages: 缓存里的全部消息（旧的在前）。
        keyword: 想找的词，留空则直接给最近的。
        limit: 最多几条。
        now: 当前时间。

    Returns:
        选中的消息，旧的在前。
    """
    limit = max(1, int(limit))
    if not messages:
        return []
    tokens = tokenize(keyword)
    if not tokens:
        return messages[-limit:]
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, message in enumerate(messages):
        haystack = f"{message.get('content', '')} {message.get('sender_name', '')}"
        hits = sum(1 for token in tokens if token in haystack)
        if hits:
            scored.append((hits, index, message))
    if not scored:
        return messages[-limit:]
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    picked = [item[2] for item in scored[:limit]]
    picked.sort(key=lambda message: _moment(message))
    return picked
