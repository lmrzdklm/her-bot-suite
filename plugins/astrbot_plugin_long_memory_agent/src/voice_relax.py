# -*- coding: utf-8 -*-
"""语音升级放宽 + 疲劳联动（2026-12-01，纯函数，方便单测）。

背景见 `notes/语音变少-结论与方案-20261201.md`：`_auto_voice_plan` 原规则只升
「整条回复 1 段文本、总段数 ≤2、≤40 字」；真实回复两段居多，于是抽中了也静默跳过。

本模块把「这一轮该不该把哪段升成语音」抽成纯函数：
1. **A 两段取短段**：两段文本时把较短那段升语音，另一段留文字 → 语音+打字混合，最像真人。
2. **B 疲劳联动**（串联 `body_shadow`）：缺觉/没精神时字数上限 40→60、抽中概率 ×1.5
   ——「累了更懒得打字」；睡着/精力恢复时不加。
3. **C 每次都带原因**：不再是静默 return，日志能看出为什么没升语音。

不 import AstrBot、不读状态；`main.py` 只调用，参数都是普通数据。
"""
from __future__ import annotations

import re

MAX_WORDS = 40             # 平时升级上限（原规则）
MAX_WORDS_TIRED = 60       # 累了放宽（仍是一句话的量）
TIRED_PROB_BOOST = 1.5     # 累了抽中概率乘数
PROB_CAP = 0.6             # 概率封顶，别因为累就把语音变成默认
SLEEP_DEBT_TIRED_HOURS = 3.0
LOW_ENERGY = 0.35

_NORM_RE = re.compile(r"[\s，。！？、,.!?~～…—\-\u3000]")


def norm_text(text: str) -> str:
    """和 main._voice_cache_norm 同一套归一化（单测/调用方都要一致）。"""
    return _NORM_RE.sub("", str(text or ""))


def body_hint(snapshot: dict | None) -> dict:
    """从 body_shadow.snapshot() 读「累不累」；拿不到就当正常，绝不让语音逻辑抛错。"""
    snap = snapshot if isinstance(snapshot, dict) else {}
    if snap.get("error"):
        return {"tired": False, "reason": "影子异常", "debt": 0.0, "energy": 1.0}
    try:
        debt = float(snap.get("sleep_debt_hours") or 0.0)
    except (TypeError, ValueError):
        debt = 0.0
    try:
        energy = float(snap.get("energy") if snap.get("energy") is not None else 1.0)
    except (TypeError, ValueError):
        energy = 1.0
    reasons = []
    if debt >= SLEEP_DEBT_TIRED_HOURS:
        reasons.append("睡眠债%.1fh" % debt)
    if energy <= LOW_ENERGY:
        reasons.append("精力%.2f" % energy)
    if snap.get("asleep"):
        reasons.append("睡着")
    return {"tired": bool(reasons), "reason": "、".join(reasons) or "状态正常",
            "debt": debt, "energy": energy}


def boosted_prob(prob: float, tired: bool) -> float:
    """抽中概率：累了 ×1.5，封顶 0.6（口径 B）。"""
    try:
        base = max(0.0, float(prob or 0.0))
    except (TypeError, ValueError):
        base = 0.0
    if not tired:
        return base
    return min(PROB_CAP, base * TIRED_PROB_BOOST)


def _get(seg, name, default=""):
    if isinstance(seg, dict):
        return seg.get(name, default)
    return getattr(seg, name, default)


def choose_upgrade(segments, in_cache, tired: bool = False) -> dict:
    """决定这一轮把哪段文本升成语音。

    参数：
        segments: 计划段列表（PlannedAction 或 {"action","text"} 字典都行）
        in_cache: 可调用，`in_cache(原文)` -> 这句在本地语音库缓存里吗
        tired:    body_hint()["tired"]
    返回：
        {"ok": bool, "index": int|None, "text": str, "mixed": bool,
         "word_limit": int, "reason": str}
    """
    segs = list(segments or ())
    limit = MAX_WORDS_TIRED if tired else MAX_WORDS
    texts = [(i, str(_get(s, "text", "") or "").strip())
             for i, s in enumerate(segs)
             if str(_get(s, "action", "")) == "text"]
    if any(str(_get(s, "action", "")) == "voice" for s in segs):
        return {"ok": False, "index": None, "text": "", "mixed": False,
                "word_limit": limit, "reason": "已经有语音段"}
    if not texts:
        return {"ok": False, "index": None, "text": "", "mixed": False,
                "word_limit": limit, "reason": "没有文本段"}
    if len(segs) > 3:
        return {"ok": False, "index": None, "text": "", "mixed": False,
                "word_limit": limit, "reason": "总段数 %d>3" % len(segs)}
    if len(texts) > 2:
        return {"ok": False, "index": None, "text": "", "mixed": False,
                "word_limit": limit, "reason": "文本 %d 段" % len(texts)}
    mixed = False
    if len(texts) == 1:
        idx, said = texts[0]
        if len(segs) > 2:
            return {"ok": False, "index": None, "text": "", "mixed": False,
                    "word_limit": limit, "reason": "单文本但总段数 %d>2" % len(segs)}
        tag = "单段"
    else:  # 两段：取较短那段（一样长取前面那句）
        texts_sorted = sorted(texts, key=lambda item: (len(item[1]), item[0]))
        idx, said = texts_sorted[0]
        mixed = True
        tag = "两段取短"
    if not said:
        return {"ok": False, "index": None, "text": "", "mixed": False,
                "word_limit": limit, "reason": "文本为空"}
    if len(said) > limit:
        return {"ok": False, "index": idx, "text": said, "mixed": mixed,
                "word_limit": limit, "reason": "%d 字>上限 %d" % (len(said), limit)}
    try:
        hit = bool(in_cache(said))
    except Exception:
        hit = False
    if not hit:
        return {"ok": False, "index": idx, "text": said, "mixed": mixed,
                "word_limit": limit, "reason": "这句不在本地语音库缓存里"}
    return {"ok": True, "index": idx, "text": said, "mixed": mixed,
            "word_limit": limit, "reason": tag + ("（疲劳放宽）" if tired else "")}


# ── 同一轮「已经用 say_voice 发过语音」标记（2026-12-09）──────────────────
# 背景：模型自己调 say_voice 发一条，插件又按 prob 把整条回复转成语音 → 一轮两条语音。
# 标记粒度＝「会话 + 这一条入站消息」，下一条消息自动失效；不用全局开关。
# 这里只做纯数据，不 import AstrBot。
TURN_FLAG_CAP = 64


def turn_token(message_id=None, message_str="", now=None) -> str:
    """一条入站消息的令牌：优先消息号；没有就用「前40字|5秒桶」（与 _voice_roll 旧兜底一致）。"""
    tok = str(message_id or "").strip()
    if tok:
        return tok
    if now is None:
        import time as _time
        now = _time.time()
    try:
        bucket = int(float(now) // 5)
    except (TypeError, ValueError):
        bucket = 0
    return "%s|%d" % (str(message_str or "")[:40], bucket)


def turn_flag_set(flags, key, token, cap: int = TURN_FLAG_CAP) -> None:
    """记下「这一轮已经发过语音」；超过 cap 先淘汰最早的一条。异常静默（语音逻辑不许抛）。"""
    if not isinstance(flags, dict) or not key:
        return
    try:
        token = str(token or "")
        if not token:
            return
        if key not in flags and len(flags) >= max(1, int(cap)):
            try:
                flags.pop(next(iter(flags)))
            except (StopIteration, KeyError):
                pass
        flags[key] = token
    except Exception:
        return


def turn_flag_hit(flags, key, token) -> bool:
    """这一轮（同一会话 + 同一消息令牌）是否已经发过语音。"""
    if not isinstance(flags, dict) or not key or not token:
        return False
    try:
        return flags.get(str(key)) == str(token)
    except Exception:
        return False
