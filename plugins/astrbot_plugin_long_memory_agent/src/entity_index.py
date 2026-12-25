# -*- coding: utf-8 -*-
"""实体抽取与加分（2026-12-26 借 Mem0 的实体库思路，不引入 NER/图数据库）。

用途：在检索候选池里做「实体命中加分」，不单独决定召回。
- 实体 = 内容块（人名/项目名/技术标识/主题短语），复用 zh_segment.content_chunks，
  不做二元组扩展（二元组是关键词容错，不是实体）。
- 归一化：英文/数字小写、压缩空白；中文去首尾虚词（content_chunks 已做）。
- 匹配：查询实体在候选文本里出现即加分，按实体长度加权，封顶防堆词。
- 也提供 index_texts() 供离线建 entity→index 倒排，先用于候选池内，不落库。
"""
from __future__ import annotations

import re

from . import zh_segment

_MAX_ENTITIES = 24
_ASCII_ENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*[A-Za-z0-9]|[A-Za-z0-9]")


def normalize_entity(value: object) -> str:
    text = " ".join(str(value or "").split()).casefold()
    return text.strip(" \t\r\n.,;:!?，。；：！？、\"'“”‘’()（）[]【】")


def extract(text: object, limit: int = _MAX_ENTITIES) -> list[str]:
    """从一句话/一条记忆里抽实体（去重保序，长实体在前）。"""
    raw = str(text or "")
    out: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        item = normalize_entity(value)
        if len(item) < 2 or item in seen:
            return
        seen.add(item)
        out.append(item)

    for chunk in zh_segment.content_chunks(raw):
        if zh_segment.has_cjk(chunk):
            if len(chunk) >= 2:
                _add(chunk)
        else:
            _add(chunk)
    # 混合串里被 content_chunks 合并的 ASCII 标识（如 "iQOO16" 里的 iQOO16）再兜一层
    for match in _ASCII_ENTITY.finditer(raw):
        token = match.group(0)
        if any(ch.isalpha() for ch in token) and len(token) >= 2:
            _add(token)
    out.sort(key=len, reverse=True)
    return out[: max(1, int(limit))]


def bonus(query_text: object, doc_text: object, cap: float = 3.0) -> float:
    """查询实体在候选文本里的命中加权分；无命中 0，封顶 cap。"""
    q_entities = extract(query_text)
    if not q_entities:
        return 0.0
    haystack = normalize_entity(doc_text)
    if not haystack:
        return 0.0
    score = 0.0
    for entity in q_entities:
        if entity in haystack:
            score += 1.0 + min(len(entity), 8) * 0.15
    return min(float(cap), score)


def index_texts(texts: list[str]) -> dict[str, list[int]]:
    """离线倒排：entity → 文本下标列表（去重保序）。"""
    index: dict[str, list[int]] = {}
    for idx, text in enumerate(texts):
        for entity in extract(text):
            bucket = index.setdefault(entity, [])
            if not bucket or bucket[-1] != idx:
                bucket.append(idx)
    return index


def hit_ids(query_text: object, index: dict[str, list[int]]) -> list[int]:
    """从倒排里找查询实体的候选文本下标（按命中实体数降序）。"""
    counts: dict[int, int] = {}
    keys = list(index)
    for entity in extract(query_text):
        matched = [key for key in keys
                   if key == entity or entity in key or key in entity]
        for key in matched:
            for idx in index.get(key, ()):
                counts[idx] = counts.get(idx, 0) + 1
    return [idx for idx, _n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]
