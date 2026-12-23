# -*- coding: utf-8 -*-
"""MMR 去冗余（2026-12-14）。

借 DSH-DSHAI `packages/cognition/lib/memory/recall-p4.js`（MIT）第 3 层：用 MMR 避免
「5 条召回全是同一件事」。这里只做**重排/筛选**，不碰分数来源。

公式（标准 MMR，贪心）：
    pick = argmax_i [ λ·rel(i) − (1−λ)·max_{j∈已选} sim(i, j) ]
rel 用召回分（cosine，已在 0..1）；sim 默认字符二元组 Jaccard（零依赖、中英文都能用）。

纯函数：不读库、不写盘、不调模型。
"""
from __future__ import annotations
from .common import normalize_text as normalize

import re
from typing import Any, Callable, Sequence

DEFAULT_LAMBDA = 0.7
# 中文按字符二元组，同一件事换个说法通常 0.5~0.75；0.85 太高等于不生效。
# 但「三分糖」和「七分糖」只差一个字，相似度也很高——那是改口不是重复，
# 所以再加两道闸：数字集合必须一致、否定极性必须一致，才允许当重复砍掉。
DROP_SIM = 0.50
_PUNCT = re.compile(r"[\s，。；：、！？,.;:!?\"'“”‘’（）()【】\[\]…—\-~·]+")




_NUM = re.compile(r"\d+(?:\.\d+)?|[一二三四五六七八九十百千万零两]+")
_NEG_CHARS = set("不没别未无禁止")


def same_numbers(a: Any, b: Any) -> bool:
    return set(_NUM.findall(str(a or ""))) == set(_NUM.findall(str(b or "")))


def neg_parity(text: Any) -> int:
    return sum(1 for ch in str(text or "") if ch in _NEG_CHARS) % 2


def bigram_sim(a: Any, b: Any) -> float:
    sa, sb = normalize(a), normalize(b)
    if not sa or not sb:
        return 0.0
    if len(sa) < 2 or len(sb) < 2:
        return 1.0 if sa == sb else 0.0
    ga = {sa[i:i + 2] for i in range(len(sa) - 1)}
    gb = {sb[i:i + 2] for i in range(len(sb) - 1)}
    both = len(ga & gb)
    return both / (len(ga) + len(gb) - both) if both else 0.0


def dedupe(items: Sequence[Any], *,
           k: int | None = None,
           lam: float = DEFAULT_LAMBDA,
           rel: Callable[[Any], float] | None = None,
           text: Callable[[Any], str] | None = None,
           sim: Callable[[Any, Any], float] | None = None,
           drop_sim: float | None = DROP_SIM) -> tuple[list[Any], int]:
    """按 MMR 重排并截到 k 条。返回 (结果, 被砍掉的条数)。

    items 原样返回元素（不复制、不改）；调用方自己决定要不要用返回顺序。
    """
    pool = list(items or ())
    total = len(pool)
    if total <= 1:
        return pool, 0
    rel_of = rel or (lambda x: float(x.get("score", 0.0) if isinstance(x, dict) else getattr(x, "score", 0.0)))
    text_of = text or (lambda x: str(x.get("subject", "") if isinstance(x, dict) else getattr(x, "subject", "")))
    sim_of = sim or bigram_sim
    want = total if k is None or int(k) <= 0 else min(total, int(k))
    lam = max(0.0, min(1.0, float(lam)))

    remaining = list(range(total))
    picked: list[int] = []
    while remaining and len(picked) < want:
        best_i, best_v = None, None
        for i in remaining:
            redundancy = 0.0
            for j in picked:
                s = sim_of(text_of(pool[i]), text_of(pool[j]))
                if s > redundancy:
                    redundancy = s
            # 近似重复直接跳过（同一条信息出现 5 次只算 1 条证据）。
            # 闸：相似度够高 + 数字一致 + 否定极性一致，三条都中才算重复。
            if drop_sim is not None and redundancy >= float(drop_sim):
                ti = text_of(pool[i])
                dup = any(
                    sim_of(ti, text_of(pool[j])) >= float(drop_sim)
                    and same_numbers(ti, text_of(pool[j]))
                    and neg_parity(ti) == neg_parity(text_of(pool[j]))
                    for j in picked)
                if dup:
                    continue
            value = lam * rel_of(pool[i]) - (1.0 - lam) * redundancy
            if best_v is None or value > best_v:
                best_i, best_v = i, value
        if best_i is None:
            break
        picked.append(best_i)
        remaining.remove(best_i)
    out = [pool[i] for i in picked]
    return out, total - len(out)
