# -*- coding: utf-8 -*-
"""逐命题原句核验（C，借 QingyiPersonal `claim_provenance` 的最小版）。

只回答一个问题：模型给的 quote 是不是证据原文里**逐字存在**的一段。

能证明的：原句逐字可定位。不能证明的：这句原话支持那条结论（语义判断仍归人）。
所以这里的结论只能用来收紧（拦下疑似改写的记忆），不能用来放宽。

纯函数：不读写库、不发网络、不调模型。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

# 少于这个字数的「原话」不足以当依据（"好的"/"嗯嗯" 这类到处都有）
QUOTE_MIN_CHARS = 8
# 只做空白归一：中文标点漂移（，/，、）和繁简**不**归一——
# 归一得越多，越容易把「改写」误判成「逐字」。
_WS = re.compile(r"\s+")


def normalize(text: Any) -> str:
    """NFC + 去掉所有空白。保留标点原样，避免把改写洗成命中。"""
    if not text:
        return ""
    return _WS.sub("", unicodedata.normalize("NFC", str(text)))


def verify_quote(quote: Any, sources: Iterable[Any]) -> bool:
    """quote 是否逐字出现在任一 source 里（归一化后子串匹配）。"""
    q = normalize(quote)
    if len(q) < QUOTE_MIN_CHARS:
        return False
    for source in sources or ():
        if q and q in normalize(source):
            return True
    return False


# ---- 2026-12-16 来源细分（借 dsh-memu-memory 的 provenance）----
SOURCE_KINDS = {"user_said", "assistant_said", "told", "imagined", "inferred", "tool", "observed"}


def normalize_source_kind(value: Any) -> str:
    v = str(value or "").strip().lower()
    return v if v in SOURCE_KINDS else ""


def classify_source_kind(explicit: Any, source_type: Any, self_flags: Iterable[Any] | None = None) -> str:
    """explicit 优先；其次按 source_type；observed 再看证据消息是不是 bot 自己发的。
    self_flags: 每条证据消息是否为 bot 自己（upstream_message_id 以 self: 开头）。
    只要有一条不是 bot 自己说的，就按 user_said（宁可当用户说的，也不把用户的话写成 bot 的）。
    """
    given = normalize_source_kind(explicit)
    if given:
        return given
    st = str(source_type or "observed").strip().lower()
    if st == "inferred":
        return "inferred"
    if st == "relayed":
        return "told"
    flags = [bool(x) for x in (self_flags or [])]
    if flags:
        return "assistant_said" if all(flags) else "user_said"
    return "observed"


def source_label(source_kind: Any) -> str:
    return {
        "user_said": "对方亲口说的",
        "assistant_said": "你自己说过/答应的（不是对方说的）",
        "told": "从别处转述来的（未必是原话）",
        "imagined": "脑补/想象出来的（不是事实）",
        "inferred": "推断出来的（不是对方原话）",
        "tool": "工具查到的结果",
        "observed": "",
    }.get(str(source_kind or ""), "")
