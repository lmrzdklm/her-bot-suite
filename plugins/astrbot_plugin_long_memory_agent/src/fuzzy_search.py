# -*- coding: utf-8 -*-
"""ASCII 拼写容错检索（2026-12-16，借 koubiiii/agy-memo-brain 的 fuzzy-cortex，MIT）。

只修正英文/命令/路径类单词的小拼写错误，中文不动。
命中为空时用它兜底再搜一次；正常能搜到时完全不介入。
"""
from __future__ import annotations

import re
from typing import Iterable

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{3,}")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{3,}")


def _edit_distance(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            value = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(value)
            row_min = min(row_min, value)
        if row_min > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def ascii_tokens(text: str) -> list[str]:
    return [m.group(0).lower() for m in _TOKEN.finditer(str(text or ""))]


def collect_vocab(texts: Iterable[str], *, limit: int = 6000) -> set[str]:
    """从文本里收 ASCII 词表，并收录去掉扩展名/路径前缀后的词干。"""
    vocab: set[str] = set()
    for text in texts:
        for match in _WORD.finditer(str(text or "")):
            token = match.group(0).lower().strip("._-")
            if len(token) < 4:
                continue
            variants = {token}
            base = token.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            if base:
                variants.add(base)
                if "." in base:
                    variants.add(base.rsplit(".", 1)[0])
            if "-" in base:
                variants.add(base.replace("-", ""))
            for item in variants:
                if 4 <= len(item) <= 64:
                    vocab.add(item)
            if len(vocab) >= limit:
                return vocab
    return vocab


def correct_query(query: str, vocab: Iterable[str]) -> tuple[str, list[tuple[str, str]]]:
    """返回 (修正后的 query, [(原词, 新词)])。"""
    vocab_list = sorted({str(v).lower() for v in vocab if len(str(v)) >= 4})
    if not vocab_list:
        return query, []

    def fix(match: re.Match[str]) -> str:
        raw = match.group(0)
        low = raw.lower()
        if low in vocab_list:
            return raw
        limit = 1 if len(low) <= 6 else 2
        best = ""
        best_d = limit + 1
        for candidate in vocab_list:
            if abs(len(candidate) - len(low)) > limit:
                continue
            if candidate[:1] != low[:1]:
                continue
            d = _edit_distance(low, candidate, limit)
            if d < best_d or (d == best_d and candidate < best):
                best, best_d = candidate, d
        if best and best_d <= limit:
            changes[0].append((raw, best))
            return best
        return raw

    changes: list[list[tuple[str, str]]] = [[]]
    fixed = _TOKEN.sub(fix, str(query or ""))
    return fixed, changes[0]
