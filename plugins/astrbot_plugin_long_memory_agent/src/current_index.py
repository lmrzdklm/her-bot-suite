# -*- coding: utf-8 -*-
"""1200 字「现行索引」（借 sytori_memory，2026-12-03）。

背景（审计 §2.9）：小注入下最划算的不是把摘要原文塞进 prompt，而是一段
**短、稳、每次注入**的现行索引——「她现在认定的事 / 关系 / 进行中的约定」。
原文细节继续走工具现查（``search_memory_summaries`` / ``memory_catalog``）。

注意：
- 这是「认定」不是「原文」：只做整理和压缩，不添加原文里没有的信息。
- 纯函数、无 IO、无副作用；输入同时兼容 dataclass 行（SummaryRecord /
  CatalogEntry）与 dict（测试/别的调用方）。
- 输出严格 ≤ ``budget`` 字（按 Python 字符数），压不下就在 budget 处截断。

接口（跨人协作固定，别改签名）::

    build_index(*, summaries, catalogs, overviews, budget=1200) -> str
"""
from __future__ import annotations

import re
from typing import Any, Iterable

_HEADER = "【现行索引】我现在认定的事（不是原文，细节用工具现查）"

# 分类关键词：宁缺毋滥，只认明显在说「还在进行/约定好」的。
_PENDING_RE = re.compile(
    r"约定|说好|答应|讲好|还没|没做|待办|准备|计划|打算|正在|进行中|"
    r"回头|之后|下次|明天|后天|下周|下个月|过几天|等.{0,6}再")
_RELATION_RE = re.compile(r"关系|称呼|叫我|喜欢|讨厌|是.{0,4}的(?:人|朋友|家人)")
_RELATION_KINDS = {"relationship"}
_TASK_KINDS = {"task", "decision"}


def _val(item: Any, key: str, default: Any = "") -> Any:
    """同时支持 dataclass/对象属性和 dict。"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit)].rstrip()


def _dedupe(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = _text(raw)
        if not text:
            continue
        key = _norm_key(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _norm_key(text: str) -> str:
    return re.sub(r"[\s，。；、！？,.!?;:：]", "", str(text or "")).lower()


def _catalog_kind(item: Any) -> str:
    return str(_val(item, "kind", "") or "").strip().lower()


def _catalog_line(item: Any) -> str:
    subject = _text(_val(item, "subject", ""))
    value = _text(_val(item, "value", ""))
    if not subject:
        return value
    if not value:
        return subject
    if value.startswith(subject):
        return value
    return "%s：%s" % (subject, value)


def _summary_text(item: Any) -> str:
    """摘要只取标题/header + 话题，正文不塞（原文走工具）。"""
    header = _text(_val(item, "header", ""))
    title = _text(_val(item, "title", ""))
    topics = _val(item, "topics", []) or []
    if not isinstance(topics, (list, tuple)):
        topics = [topics]
    topic_text = "、".join(_text(x) for x in list(topics)[:4] if _text(x))
    main = header or title
    if main and topic_text:
        return "%s（%s）" % (main, topic_text)
    return main or topic_text


def _doing_items(overviews: Iterable[Any]) -> list[str]:
    rows = list(overviews or [])
    # current=True 的排最前（当前会话正在发生的事）
    rows.sort(key=lambda x: 0 if _val(x, "current", False) else 1)
    out: list[str] = []
    for item in rows[:6]:
        origin = _text(_val(item, "origin", ""))
        gist = _text(_val(item, "gist", ""))
        topics = _val(item, "topics", []) or []
        if not isinstance(topics, (list, tuple)):
            topics = [topics]
        tail = "、".join(_text(x) for x in list(topics)[:3] if _text(x))
        part = gist or tail
        if not part:
            continue
        if origin:
            part = "%s：%s" % (origin, part)
        out.append(part)
    return _dedupe(out)


def _relation_items(catalogs: Iterable[Any], summaries: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in catalogs or ():
        kind = _catalog_kind(item)
        subject = _text(_val(item, "subject", ""))
        value = _text(_val(item, "value", ""))
        if kind in _RELATION_KINDS or (subject and _RELATION_RE.search(subject)):
            out.append(_catalog_line(item))
        elif value and _RELATION_RE.search(value):
            out.append(_catalog_line(item))
    # 摘要里明确提到关系/称呼的，也收一条（标题级，不展开正文）
    for item in summaries or ():
        text = _summary_text(item)
        if text and _RELATION_RE.search(text):
            out.append(text)
    return _dedupe(out)


def _pending_items(catalogs: Iterable[Any], summaries: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in catalogs or ():
        kind = _catalog_kind(item)
        line = _catalog_line(item)
        if kind in _TASK_KINDS or (line and _PENDING_RE.search(line)):
            out.append(line)
    for item in summaries or ():
        text = _summary_text(item)
        if text and _PENDING_RE.search(text):
            out.append(text)
    return _dedupe(out)


def _fact_items(catalogs: Iterable[Any], summaries: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in catalogs or ():
        out.append(_catalog_line(item))
    for item in summaries or ():
        out.append(_summary_text(item))
    return _dedupe(out)


def build_index(*, summaries: Iterable[Any], catalogs: Iterable[Any],
                overviews: Iterable[Any], budget: int = 1200) -> str:
    """把摘要/账本/会话近况压成一段 ≤budget 字的「现行索引」。

    优先级：当前在做什么 > 关系认定 > 进行中的约定 > 最近认定的关键事实。
    空数据返回 ""；任何输入异常都被吞掉（返回已生成的部分）。
    """
    try:
        limit = int(budget)
    except (TypeError, ValueError):
        limit = 1200
    if limit <= 0:
        return ""
    try:
        sections = [
            ("当前在做什么", _doing_items(overviews)),
            ("关系认定", _relation_items(catalogs, summaries)),
            ("进行中的约定", _pending_items(catalogs, summaries)),
            ("关键事实", _fact_items(catalogs, summaries)),
        ]
    except Exception:
        return ""

    # 跨块去重：同一条「关系」不该在「关系认定」和「关键事实」各说一遍
    used: set[str] = set()
    section_lines: list[str] = []
    for name, items in sections:
        fresh = [x for x in items if _norm_key(x) and _norm_key(x) not in used]
        if not fresh:
            continue
        # 单块最多吃 34% 预算，避免「当前在做什么」把后面几块全挤掉
        left = limit - len("\n".join(section_lines)) - (1 if section_lines else 0)
        if left <= len(name) + 2:
            break
        cap = min(max(60, int(limit * 0.34)), left)
        body = "；".join(_clip(x, 120) for x in fresh[:6])
        line = "%s：%s" % (name, body)
        if len(line) > cap:
            line = _clip(line, cap)
        for item in fresh[:6]:
            used.add(_norm_key(item))
        section_lines.append(line)
        if len("\n".join(section_lines)) >= limit:
            break

    if not section_lines:
        return ""
    chunks: list[str] = []
    if limit > len(_HEADER) + 20:
        chunks.append(_HEADER)
    chunks.extend(section_lines)
    text = "\n".join(chunks)
    if len(text) > limit:
        text = text[:limit]
    return text.rstrip()
