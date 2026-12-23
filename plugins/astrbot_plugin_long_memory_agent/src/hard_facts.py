# -*- coding: utf-8 -*-
"""硬事实回填（2026-12-16，借 koubiiii/agy-memo-brain 的 extractHardFacts，MIT）。

摘要压缩后会漏掉路径、命令、报错码这类以后要照着做的“硬线索”。
这里在摘要写入前把原文里出现、摘要里却没有的硬线索补回摘要末尾；
只补少量（默认 8 条 / 320 字），绝不把整段原文塞回去。
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

_ACTIONABLE = (
    re.compile(r"(?:[A-Za-z]:[\\/]|%[A-Z_]+%[\\/])[^\s`\"')\]}>，。；！？、|*]+"),
    re.compile(r"(?:~\/|\/(?:tmp|etc|usr|var|opt|home|root|sdcard|usr\/local)\/)[^\s`\"')\]}>，。；！？、|*]+"),
    re.compile(r"\bHK(?:LM|CU|CR|U|CC):?\\[^\s`\"')\]}>，。；！？]+"),
    re.compile(r"\b(?:\d{1,3}(?:\.\d{1,3}){3}|localhost):\d{2,5}\b"),
    re.compile(r"\b[A-Za-z0-9_.\u4e00-\u9fff-]+\.(?:ps1|mjs|cjs|js|ts|py|json|md|sys|exe|dll|cmd|bat|sh|html|yaml|yml|db|txt|vhdx|vhd|zip|log|ini|toml|cfg)\b", re.I),
    re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+){1,6}\b"),
    re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+){2,5}\b"),
    re.compile(r"`([^`\n]{2,64})`"),
)

_AUX = (
    re.compile(r"\b\d+(?:\.\d+)?\s?(?:GB|MB|KB|TB|ms|秒|分钟|小时|步|张|%)\b", re.I),
)

_TRAIL = re.compile(r"[.,;:，。；：]+$")


def extract_hard_facts(texts: str | Iterable[str] | None, *, actionable_only: bool = True) -> list[str]:
    if texts is None:
        return []
    if isinstance(texts, str):
        chunks: Sequence[str] = (texts,)
    else:
        chunks = list(texts)
    found: list[str] = []
    seen: set[str] = set()
    patterns = _ACTIONABLE if actionable_only else (*_ACTIONABLE, *_AUX)
    for chunk in chunks:
        src = str(chunk or "")
        if not src:
            continue
        for pattern in patterns:
            for match in pattern.finditer(src):
                value = (match.group(1) if match.groups() else match.group(0)).strip()
                value = _TRAIL.sub("", value)
                if not (2 <= len(value) <= 90):
                    continue
                if any(x in value for x in ("*", "<", ">", "http://127.0.0.1:64113")):
                    continue
                key = value.lower()
                if key in seen:
                    continue
                seen.add(key)
                found.append(value)
    return found


def backfill_hard_facts(texts: str | Iterable[str], body: str, *,
                        limit: int = 8, max_chars: int = 320) -> tuple[str, list[str]]:
    """把摘要里没出现的硬线索补到正文末尾。返回 (新正文, 补了哪些)。"""
    body = str(body or "")
    haystack = body.lower()
    picked: list[str] = []
    used = 0
    for fact in extract_hard_facts(texts, actionable_only=True):
        if fact.lower() in haystack:
            continue
        if fact in picked:
            continue
        cost = len(fact) + 1
        if len(picked) >= limit or used + cost > max_chars:
            break
        picked.append(fact)
        used += cost
    if not picked:
        return body, []
    addition = "\n硬线索：" + "；".join(picked)
    base = body.rstrip()
    return (base + addition) if base else addition.lstrip("\n"), picked
