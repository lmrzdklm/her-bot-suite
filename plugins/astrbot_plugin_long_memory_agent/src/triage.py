# -*- coding: utf-8 -*-
"""群聊分诊（2026-12-07，学 AngelHeart 的「前台→便宜秘书→贵模型」思路）。

只做**规则层**：先把明显不需要任何 LLM 判定的消息挡掉，可疑的照旧交给
采样 + 攒批判定。不引入第二个模型调用、不改变 @/唤醒语义。

契约：decide(text, recent) -> ("skip", 原因) 或 ("judge", "ok")。
"""
from __future__ import annotations

import re
import time
import unicodedata

MAX_KEEP = 60

_FILLER_RE = re.compile(
    r"^[嗯哦啊哈额草靠哎唉嘿唔哇呀嘛呢吧了啦呵嗨诶欸呃啧~～、。…\.\!\！\?？\s]+$"
)


def normalize(text) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    return (0x1F000 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or (0xFE00 <= cp <= 0xFE0F)


def is_pure_noise(text) -> bool:
    """纯符号 / 纯表情 / 空白。"""
    s = normalize(text)
    if not s:
        return True
    stripped = "".join(
        ch for ch in s
        if not _is_emoji(ch) and unicodedata.category(ch)[0] not in ("P", "S", "Z")
    )
    return not stripped


def is_filler(text) -> bool:
    """语气词/单字附和：长度 ≤ 6 且全由语气词+标点组成。"""
    s = normalize(text)
    return 0 < len(s) <= 6 and bool(_FILLER_RE.match(s))


def should_skip(text, recent=(), now=None, window_seconds=600):
    """规则层三挡；返回原因字符串（空 = 放行）。"""
    s = normalize(text)
    if is_pure_noise(s):
        return "纯符号/表情"
    if is_filler(s):
        return "语气词"
    t = time.time() if now is None else float(now)
    for item in recent or ():
        try:
            n, ts = item
        except (TypeError, ValueError):
            continue
        if n == s and t - float(ts) <= max(0, int(window_seconds)):
            return "窗口内重复"
    return ""


def decide(text, recent=(), now=None, window_seconds=600):
    why = should_skip(text, recent=recent, now=now, window_seconds=window_seconds)
    if why:
        return "skip", why
    return "judge", "ok"


def mark_seen(store, key, text, now=None, keep=MAX_KEEP) -> None:
    """把这条记进 store[key]，供窗口内去重。store 是调用方持有的 dict。"""
    s = normalize(text)
    if not s or store is None:
        return
    t = time.time() if now is None else float(now)
    bucket = store.setdefault(str(key), [])
    bucket.append((s, t))
    if len(bucket) > keep:
        del bucket[:-keep]
