# -*- coding: utf-8 -*-
"""暗影（shadow）：借自 dsh-longing 的两条机制，只算/只打日志，不改状态、不改提示词。

① 数值互压 + 软上限回落
   现有九根情绪（state_core.EMOTION_BASE）是把值硬夹在 0..1；这里模拟「允许越界到 1.15、
   每小时往回落」以及「强的维度压弱的维度」，用来观察：如果真开，会扣掉多少、哪些维度长期顶格。

② 主动判据归一处
   proactive 的拦截现在散在多处（quiet / life / rules / budget / recent / risk），这里把它们
   汇成一个结论：能不能开口、卡在哪一环、今天用了几次。调用方只打日志，不据此改变行为。

开关：环境变量 DSH_DESIRE_SHADOW=0 可整体关掉（默认开，但只影响日志）。
"""
from __future__ import annotations

import os
import time

SOFT_CAP = 1.15          # 软上限：允许短暂越界到这个值
RETREAT_PER_HOUR = 0.10  # 越界部分每小时回落多少
ENABLED = os.environ.get("DSH_DESIRE_SHADOW", "1") != "0"

# (压制者, 被压制者, 权重)：只有压制者明显高于中点（>0.5）才生效
COUPLE = (
    ("angry", "happy", 0.25),
    ("worry", "curious", 0.20),
    ("tired", "curious", 0.15),
    ("jealous", "happy", 0.10),
    ("sad", "happy", 0.15),
)

_LOG_AT: dict = {}


def should_log(key: str, gap: float = 600.0, now: float | None = None) -> bool:
    """同一个 key 至少隔 gap 秒才打一次日志（纯内存，不写盘）。"""
    now = now if now is not None else time.time()
    last = float(_LOG_AT.get(key) or 0.0)
    if now - last < gap:
        return False
    _LOG_AT[key] = now
    return True


def soft_ceiling(value: float, ceiling: float = 1.0, cap: float = SOFT_CAP,
                 per_hour: float = RETREAT_PER_HOUR, hours: float = 0.0) -> float:
    """越界值按每小时 per_hour 回落到 ceiling；<=ceiling 的原样返回。"""
    v = max(0.0, min(cap, float(value)))
    if v <= ceiling:
        return v
    return max(ceiling, v - per_hour * max(0.0, float(hours)))


def coupled(dims: dict, hours: float = 0.0) -> tuple[dict, dict]:
    """维度互压 + 软上限回落。返回 (新值, 变化量)；变化量只留 >=0.005 的项。"""
    out = {k: max(0.0, min(SOFT_CAP, float(v))) for k, v in (dims or {}).items()}
    delta: dict = {}
    for src, dst, weight in COUPLE:
        s, d = out.get(src), out.get(dst)
        if s is None or d is None:
            continue
        excess = max(0.0, s - 0.5)
        cut = d * weight * excess
        if cut > 0:
            out[dst] = max(0.0, d - cut)
            delta[dst] = delta.get(dst, 0.0) - cut
    for k, v in list(out.items()):
        if v > 1.0:
            nv = soft_ceiling(v, hours=hours)
            if nv != v:
                delta[k] = delta.get(k, 0.0) + (nv - v)
                out[k] = nv
    return out, {k: round(v, 3) for k, v in delta.items() if abs(v) >= 0.005}


def worth(want: float, reason: float, willingness: float, reason_weight: float = 0.6) -> float:
    """有效欲望 =（想要 − 顾虑×权重）× 意愿，夹到 0..1。"""
    w = max(0.0, min(1.0, float(want)))
    r = max(0.0, min(1.0, float(reason)))
    will = max(0.0, min(1.0, float(willingness)))
    return max(0.0, min(1.0, (w - r * reason_weight) * will))


def proactive_verdict(*, quiet: bool = False, life_ok: bool = True,
                      rhythm_ok: bool = True, rhythm_reason: str = "",
                      budget_used: int = 0, budget_max: int = 2,
                      recent_age: float | None = None, recent_gap: float = 3 * 3600,
                      risk_hold: bool = False, risk_note: str = "") -> dict:
    """把分散的主动判据收成一个结论（只给日志看，不参与决策）。"""
    blockers = []
    if quiet:
        blockers.append("quiet")
    if not life_ok:
        blockers.append("life")
    if not rhythm_ok:
        blockers.append("rhythm:%s" % (rhythm_reason or "?"))
    if budget_used >= budget_max:
        blockers.append("budget")
    if recent_age is not None and recent_age < recent_gap:
        blockers.append("recent")
    if risk_hold:
        blockers.append("risk")
    if recent_age is not None and recent_age < recent_gap:
        next_hint = "刚聊过，还要等 %.0f 分钟" % ((recent_gap - recent_age) / 60)
    elif budget_used >= budget_max:
        next_hint = "今日额度已满"
    elif risk_hold:
        next_hint = "风险 hold"
    elif blockers:
        next_hint = blockers[0]
    else:
        next_hint = "现在可开口"
    return {
        "allowed": not blockers,
        "blockers": blockers,
        "next_hint": next_hint,
        "today": "%d/%d" % (budget_used, budget_max),
        "risk": risk_note,
    }


def describe(dims: dict, hours: float = 0.0) -> str:
    """给日志用的一行摘要；没有可扣的就返回空串。"""
    _, delta = coupled(dims, hours=hours)
    if not delta:
        return ""
    parts = ["%s%+.2f" % (k, v) for k, v in sorted(delta.items(), key=lambda kv: kv[1])[:4]]
    over = [k for k, v in (dims or {}).items() if float(v) > 1.0]
    return "扣押=%s%s" % (" ".join(parts), (" 顶格=%s" % ",".join(over)) if over else "")
# —— 借「意志/梦游」的一条：行动前写清「想做什么 / 为什么 / 做到哪算成」——
# 只生成结构化卡片 + 一行日志，不参与任何决策（2026-12-12）。
def decision_card(kind: str, *, want: str = "", why: str = "",
                  done_when: str = "", evidence: str = "") -> dict:
    """把一个「想做的事」写成卡片。空字段原样保留，方便日志里看出缺哪一块。"""
    return {
        "kind": str(kind or "").strip(),
        "want": str(want or "").strip(),
        "why": str(why or "").strip(),
        "done_when": str(done_when or "").strip(),
        "evidence": str(evidence or "").strip(),
    }


def card_complete(card: dict) -> bool:
    """三块齐了才算「想清楚」：想做什么、为什么、做到哪算成。"""
    if not isinstance(card, dict):
        return False
    return all(str(card.get(k) or "").strip() for k in ("want", "why", "done_when"))


def card_line(card: dict) -> str:
    """一行日志；三块不齐时把缺的那块标出来，方便以后发现「又想不清楚就动手」。"""
    if not isinstance(card, dict) or not str(card.get("want") or "").strip():
        return ""
    missing = [name for key, name in (("why", "为什么"), ("done_when", "算成什么"))
               if not str(card.get(key) or "").strip()]
    line = "想做什么：%s | 为什么：%s | 做到哪算成：%s" % (
        card.get("want", ""), card.get("why") or "（没写）", card.get("done_when") or "（没写）")
    if card.get("evidence"):
        line += " | 依据：%s" % card["evidence"]
    if missing:
        line += " | 缺：%s" % "、".join(missing)
    return line
