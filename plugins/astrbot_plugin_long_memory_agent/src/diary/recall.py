"""按当前话题挑出该被想起来的日记。

不用向量：中文取二元组、英文取单词，和正文/心情/没说出口的话做匹配，
再叠加档位权重和新鲜度。这样既不需要 embedding 服务，也足够「模糊」。
"""

from __future__ import annotations

import re

from .store import Entry
from .tiers import tier_of

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[a-zA-Z][a-zA-Z0-9_\-]{2,}")

_STOP_BIGRAMS = {
    "我们", "你们", "他们", "她们", "什么", "怎么", "这个", "那个", "时候",
    "现在", "可以", "因为", "所以", "但是", "然后", "就是", "没有", "一个",
    "不是", "自己", "知道", "觉得", "还是", "已经", "真的", "可能", "如果",
    "今天", "昨天", "明天", "一下", "有点", "这样", "那样", "东西", "事情",
    "感觉", "不是", "是在", "了的", "了的", "我的", "你的", "他的", "她的",
}


def tokenize(text: str) -> set[str]:
    """把一句话拆成用于匹配的 token。

    Args:
        text: 任意文本。

    Returns:
        中文二元组与英文单词的集合。
    """
    tokens: set[str] = set()
    for run in _CJK_RUN.findall(str(text or "")):
        if len(run) == 1:
            continue
        for index in range(len(run) - 1):
            bigram = run[index : index + 2]
            if bigram not in _STOP_BIGRAMS:
                tokens.add(bigram)
    for word in _WORD.findall(str(text or "")):
        tokens.add(word.lower())
    return tokens


def _haystack(entry: Entry) -> str:
    """一条日记里可以拿来匹配的全部文字。"""
    return f"{entry.content}\n{entry.mood}\n{entry.unsaid}"


def score(entry: Entry, tokens: set[str], now) -> float:
    """给一条日记算相关度。

    Args:
        entry: 日记。
        tokens: 当前话题的 token。
        now: 当前时间。

    Returns:
        相关度，0 表示完全没沾边。
    """
    haystack = _haystack(entry)
    hit = sum(len(token) for token in tokens if token in haystack)
    if hit <= 0:
        return 0.0
    value = float(hit) * 2.0
    value += {"normal": 0.0, "important": 1.2, "unforgettable": 2.4}[
        tier_of(entry.tier).key
    ]
    age_days = max(0.0, (now - entry.created_at).total_seconds() / 86400.0)
    value += max(0.0, 3.0 - age_days / 15.0)
    return value


def select(
    entries: list[Entry],
    query: str,
    now,
    *,
    limit: int = 8,
    recent_slots: int = 2,
) -> list[Entry]:
    """挑出这一轮要注入的日记。

    先按话题相关度取，再补几条「近期保留」，避免只靠相似度把人记成数据库。

    Args:
        entries: 候选日记（通常只传 active / shelved）。
        query: 当前用户说的话。
        now: 当前时间。
        limit: 最多返回几条。
        recent_slots: 给最近写的日记留几个位置。

    Returns:
        按重要程度排好序的日记列表。
    """
    limit = max(1, int(limit))
    if not entries:
        return []
    tokens = tokenize(query)
    ranked: list[tuple[float, Entry]] = []
    if tokens:
        for entry in entries:
            value = score(entry, tokens, now)
            if value > 0:
                ranked.append((value, entry))
    ranked.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)

    selected: list[Entry] = [entry for _, entry in ranked[:limit]]
    seen = {entry.id for entry in selected}

    recent_slots = max(0, int(recent_slots))
    if recent_slots and len(selected) < limit:
        for entry in sorted(entries, key=lambda item: item.created_at, reverse=True):
            if len(selected) >= limit:
                break
            if entry.id in seen:
                continue
            selected.append(entry)
            seen.add(entry.id)
            recent_slots -= 1
            if recent_slots <= 0:
                break
    return selected


def select_by_days(entries: list[Entry], days: int, now) -> list[Entry]:
    """按天数翻日记时用：取最近 days 天写下的条目。"""
    if days <= 0:
        return []
    span = days * 86400.0
    return [
        entry
        for entry in entries
        if (now - entry.created_at).total_seconds() <= span
    ]
