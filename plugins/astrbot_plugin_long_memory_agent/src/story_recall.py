# -*- coding: utf-8 -*-
"""故事化回忆（2026-12-17，轻量版，借视频里的 PAR 思路）。

PAR 原版：扩散激活图检索 + 用隔离模型把节点还原成故事文本。我们没重造图检索，
只做最后一步：把这一轮已经取到的记忆条目按时间串成一小段「有前因后果」的
叙述，替掉排排坐的条目列表，让模型读起来像回忆而不是查表。

纯函数、零模型调用；可由环境变量关掉：
- DSH_STORY_RECALL=0      关闭（不日志不注入）
- DSH_STORY_RECALL=shadow 只打日志不注入
- 默认 1                 开启注入（lean 小注入模式自动跳过）
"""
from __future__ import annotations
from .common import row_get as _get

import os
import re
from typing import Any

_MODE = (os.environ.get("DSH_STORY_RECALL", "1") or "1").strip().lower()
ENABLED = _MODE != "0" and _MODE != "off"
SHADOW = _MODE in ("shadow", "log")
DEFAULT_MAX_CHARS = max(120, min(1000, int(os.environ.get("DSH_STORY_MAX_CHARS", "420") or 420)))
MIN_ITEMS = 2

_PUNCT = re.compile(r"\s+")


def enabled() -> bool:
    return ENABLED


def shadow_only() -> bool:
    return SHADOW


def max_chars() -> int:
    return DEFAULT_MAX_CHARS




def _clip_time(value: Any) -> str:
    text = str(value or "")
    if len(text) >= 10:
        return text[:10]
    return text


def build(catalog_rows: Any, summary_rows: Any = (), recent_messages: Any = (),
          max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """把记忆条目串成短故事；不足 2 条或以任何理由失败时返回空串。"""
    items: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(at: Any, text: str) -> None:
        flat = _PUNCT.sub(" ", text).strip(" ，。；：")
        if len(flat) < 4:
            return
        key = flat[:36]
        if key in seen:
            return
        seen.add(key)
        items.append((_clip_time(at), flat[:90]))

    for row in list(catalog_rows or ())[:10]:
        kind = str(_get(row, "kind", "") or "fact")
        subject = str(_get(row, "subject", "") or "").strip()
        value = str(_get(row, "value", "") or "").strip()
        if not value:
            continue
        _add(_get(row, "updated_at", ""), "%s：%s" % (subject or kind, value))
    for row in list(summary_rows or ())[:3]:
        title = str(_get(row, "title", "") or "").strip()
        body = str(_get(row, "body", "") or "").strip()
        if not (title or body):
            continue
        _add(_get(row, "created_at", ""),
             "%s：%s" % (title or "那阵子", (body or "")[:80]))
    if len(items) < MIN_ITEMS:
        return ""

    # 有时间按时间正序，像回放；没时间的保持原顺序放后面
    dated = sorted([it for it in items if it[0]], key=lambda it: it[0])
    undated = [it for it in items if not it[0]]
    ordered = dated + undated
    pieces: list[str] = []
    used = 0
    for at, text in ordered:
        prefix = ("记得 %s，" % at) if at else "还记得，"
        sentence = prefix + text + "。"
        if used + len(sentence) > max_chars:
            break
        pieces.append(sentence)
        used += len(sentence)
    if len(pieces) < MIN_ITEMS:
        pieces = pieces[:0]
    return "".join(pieces)
