# -*- coding: utf-8 -*-
"""memewiki 梗库桥：长程记忆查词兜底读 memewiki 的解释结果。

只调用 memewiki 已注册的 LLM 工具 ``search_meme_wiki``（只读查询），
查到结果后再写进长程记忆自己的 group_lexicon 词库；不直接改对方数据文件。
memewiki 未加载或工具不可用时返回 None。
"""
from __future__ import annotations

import inspect
from typing import Any

MISMATCH_MARKERS = ("没有收录", "查不了", "查询词为空")


async def _call_tool(tool: Any, event: Any, term: str) -> str | None:
    handler = getattr(tool, "handler", None)
    if not callable(handler):
        handler = getattr(tool, "run", None)
    if not callable(handler):
        return None
    result = handler(event, query=term)
    if inspect.isawaitable(result):
        result = await result
    elif inspect.isasyncgen(result):
        chunks: list[str] = []
        async for chunk in result:
            if isinstance(chunk, str):
                chunks.append(chunk)
            else:
                text = getattr(chunk, "get_plain_text", None)
                if callable(text):
                    chunks.append(str(text()))
        result = "\n".join(chunks)
    if result is None:
        return None
    text = str(result).strip()
    if not text:
        return None
    if any(marker in text for marker in MISMATCH_MARKERS):
        return None
    return text[:400]


async def lookup(event: Any, term: str, tool: Any) -> str | None:
    """用 memewiki 的 search_meme_wiki 工具查词；命中返回解释文本。"""
    term = str(term or "").strip()
    if not term or tool is None:
        return None
    try:
        return await _call_tool(tool, event, term)
    except Exception:  # noqa: BLE001 - 兜底失败不能影响长程记忆查询
        return None
