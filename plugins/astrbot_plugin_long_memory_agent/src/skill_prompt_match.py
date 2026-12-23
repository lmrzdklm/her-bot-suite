"""拓展提示词按需匹配（影子用）。

借 Cortico「经验卡只注入匹配的那张」：先记录「如果只在用户消息匹配时才
注入拓展卡/提示词，会保留哪些、分数多少」，**不改任何注入文本**。
纯函数：不读盘、不写盘、不调模型，任何输入都不抛异常。
score 0~100，越大越像同一种任务。
"""

import math
import os
import re

_CJK = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[a-z0-9_]")
_OFF_VALUES = {"0", "off", "false", "no"}


def shadow_enabled() -> bool:
    """DSH_SKILL_PROMPT_SHADOW 默认开；设 0/off/false/no 关。"""
    try:
        raw = os.environ.get("DSH_SKILL_PROMPT_SHADOW", "1")
        return str(raw).strip().lower() not in _OFF_VALUES
    except Exception:
        return False


def on_enabled() -> bool:
    """正式生效开关（2026-12-22）：DSH_SKILL_PROMPT_MODE=on 时按匹配收窄能力卡。"""
    try:
        raw = os.environ.get("DSH_SKILL_PROMPT_MODE", "log")
        return str(raw).strip().lower() in ("1", "on", "true", "yes")
    except Exception:
        return False


def _tokens(text) -> dict:
    """中文 bigram（权重 1）+ 英文/数字词（权重 2）。"""
    s = str(text or "").lower()
    out: dict = {}

    def add(t: str, w: int) -> None:
        if t and (t not in out or out[t] < w):
            out[t] = w

    cjk = ""
    word = ""

    def flush_cjk() -> None:
        nonlocal cjk
        for i in range(len(cjk) - 1):
            add(cjk[i:i + 2], 1)
        cjk = ""

    def flush_word() -> None:
        nonlocal word
        if len(word) >= 2:
            add(word, 2)
        word = ""

    for ch in s:
        if _CJK.match(ch):
            flush_word()
            cjk += ch
        elif _LATIN.match(ch):
            flush_cjk()
            word += ch
        else:
            flush_cjk()
            flush_word()
    flush_cjk()
    flush_word()
    return out


def score_prompt(user_text, candidate_text) -> float:
    """余弦式相似度 0~100（一位小数）；空/坏输入返回 0.0。"""
    try:
        q = _tokens(user_text)
        d = _tokens(candidate_text)
        if not q or not d:
            return 0.0
        wa = sum(q.values())
        wb = sum(d.values())
        shared = 0
        for t, w in d.items():
            if t in q:
                shared += min(w, q[t])
        if not shared or not wa or not wb:
            return 0.0
        return round((shared / math.sqrt(wa * wb)) * 1000) / 10.0
    except Exception:
        return 0.0


def rank_candidates(candidates, user_text, limit: int = 2,
                    min_score: float = 2.0) -> dict:
    """返回 {'ranked': 前 5 名（有分就列）, 'picked': 达阈值取前 limit 条}。"""
    rows = []
    try:
        for c in candidates if isinstance(candidates, (list, tuple)) else []:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            score = score_prompt(user_text, c.get("text", ""))
            if score > 0:
                rows.append({"id": str(c["id"]), "score": score})
    except Exception:
        rows = []
    rows.sort(key=lambda r: (-r["score"], r["id"]))
    try:
        lim = max(0, int(limit))
        ms = float(min_score)
    except Exception:
        lim, ms = 2, 5.0
    picked = [r for r in rows if r["score"] >= ms][:lim]
    return {"ranked": rows[:5], "picked": picked}
