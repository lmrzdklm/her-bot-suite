# -*- coding: utf-8 -*-
"""中文自切词（借「鲸梦」思路，自己实现，不依赖第三方分词库）。

为什么不用 FTS5：FTS5 的 unicode61 把连续汉字当作一个整 token，中文没有空格，
「宿舍用电」和「宿舍水电」在它眼里毫不相干；而且问题句里的「你还记得」「之前」
这类虚词会把整句变成一个永远匹配不上的 token。

这里做的是「先把虚词切掉，再对剩下的内容块出二元组」：
  1. 按标点和常见虚词/问句骨架切开；
  2. 去掉内容块首尾的单字虚词；
  3. 每个内容块保留整块（长词）和它的相邻二元组（漏字容错）。
例如「你还记得之前聊过的宿舍用电合规性吗」→ 宿舍用电合规性 + 宿舍/舍用/用电/…
不联网、不读词典文件，云端和小满容器都能跑。
"""
from __future__ import annotations

import re
from collections.abc import Iterable

_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_TOKEN = re.compile(r"[A-Za-z0-9_]+|[\u3400-\u4dbf\u4e00-\u9fff]+")
_PUNCT = re.compile(r"[^0-9A-Za-z_\u3400-\u4dbf\u4e00-\u9fff]+", re.UNICODE)

# 多字虚词/问句骨架：整句切词时直接丢掉（按长度从长到短替换，避免「还记得」残留「记」）。
_STOP_PHRASES = sorted({
    "你还记得", "还记得吗", "记不记得", "你还记不记得", "你记得",
    "之前", "以前", "上次", "那次", "刚才", "先前", "刚刚", "早些时候",
    "聊过", "说过", "提过", "讲过", "提到过", "谈论过", "聊到", "说到",
    "那个", "这个", "那些", "这些", "那件", "这件",
    "事情", "事儿", "是什么", "为什么", "怎么样", "怎么回事", "怎么",
    "什么", "是不是", "有没有", "能不能", "可不可以", "可以吗",
    "请问", "帮我", "帮忙", "查查", "找找", "看看", "回忆", "一下",
    "关于", "有关", "我们", "你们", "他们", "她们", "它们",
    "那件事", "这件事", "还记得", "记得",
}, key=len, reverse=True)

_EDGE_STOP = set("的了吗呢啊吧呀哦嘛是在有和跟与把被就都也还又很太这那个们我你他她它")


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RUN.search(text or ""))


def has_cjk(text: str) -> bool:
    """查询里是否含汉字（含汉字就绕开 FTS5，走自切词 + LIKE 打分）。"""
    return _has_cjk(str(text or ""))


def _trim_edges(chunk: str) -> str:
    start, end = 0, len(chunk)
    while start < end and chunk[start] in _EDGE_STOP:
        start += 1
    while end > start and chunk[end - 1] in _EDGE_STOP:
        end -= 1
    return chunk[start:end]


def _split_stopwords(piece: str) -> list[str]:
    for phrase in _STOP_PHRASES:
        if phrase in piece:
            piece = piece.replace(phrase, " ")
    return [p for p in piece.split() if p]


def content_chunks(text: str) -> list[str]:
    """只保留有内容的中文块/英文词，去掉问句虚词。顺序为出现顺序。"""
    out: list[str] = []
    for raw_piece in _PUNCT.split(str(text or "")):
        if not raw_piece:
            continue
        for piece in _split_stopwords(raw_piece):
            for match in _TOKEN.finditer(piece):
                token = match.group(0)
                if _has_cjk(token):
                    token = _trim_edges(token)
                    if len(token) < 2:
                        continue
                else:
                    token = token.casefold()
                    if len(token) < 2 and not token.isdigit():
                        continue
                out.append(token)
    return out


def terms(text: str, max_terms: int = 20) -> list[str]:
    """把一句话切成检索词：长内容块在前，相邻二元组在后，去重保序。

    二元组用于容错（原文写「宿舍水电」也能被「宿舍」命中），长块用于提高精度。
    """
    chunks = content_chunks(text)
    result: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        if term and term not in seen:
            seen.add(term)
            result.append(term)

    # 先放长块（更具体），再放二元组（更宽松）
    for chunk in sorted(chunks, key=len, reverse=True):
        _add(chunk)
        if len(chunk) >= 3 and _has_cjk(chunk):
            for i in range(len(chunk) - 1):
                _add(chunk[i:i + 2])
    # 英文词与数字原样保留
    for chunk in chunks:
        if not _has_cjk(chunk):
            _add(chunk)
    return result[:max(1, int(max_terms))]


def iter_terms(texts: Iterable[str]) -> list[str]:
    """多段文本合并切词（去重保序），给索引/候选词表用。"""
    merged: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for term in terms(text):
            if term not in seen:
                seen.add(term)
                merged.append(term)
    return merged
