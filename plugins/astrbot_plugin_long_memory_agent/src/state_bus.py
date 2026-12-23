# -*- coding: utf-8 -*-
"""状态总线（2026-12-13）：把以前分散的影子机制串成一条流水线。

只做编排，不引入新行为：各模块仍是纯函数，bus 负责
① 统一入口拿上下文 → ② 各机制算各自的信号 → ③ 按预算给每个注入块定配额/顺序
→ ④ 输出一个 dict（给注入用）+ 一行影子日志（给核对用）。

联动点（以前各算各的、现在互相喂）：
- 情绪组合 → 决定「关系」板块的预算权重
- 暗涌扣押(coupled) → 决定「主动/需求」权重，且 verdict.allowed 时冷启动条目优先
- 边界账有未兑现 → 「规则/决定」权重上调，钉子优先挑 rule/decision
- 冷启动触发 → 钉子块与冷启动块合并成同一批入口，不重复给额度
- 全局 chars 预算 → 超了就按权重截断（MemEvolve 的 resource-aware）

红线：结果只能进「最后一条用户消息」的动态块，不进 system（否则打穿前缀缓存）。
"""
from __future__ import annotations

import time
from typing import Mapping, Sequence

try:  # 云端：插件包内相对导入
    from . import boundary_ledger
    from . import cold_start as cold_start_mod
    from . import desire_shadow, emotion_combo, pin_title
except ImportError:  # 本地单测
    import boundary_ledger
    import cold_start as cold_start_mod
    import desire_shadow, emotion_combo, pin_title

_LAST: dict = {}


def should_log(key: str, gap: float = 1800.0, now: float | None = None) -> bool:
    """影子行节流：同一个 key 至少隔 gap 秒才再打一行（默认 30 分钟）。"""
    now = time.time() if now is None else float(now)
    last = _LAST.get(key)
    if last is not None and now - last < gap:
        return False
    _LAST[key] = now
    return True

BASE_WEIGHTS = {"profile": 0.22, "memory": 0.28, "pins": 0.20, "cold": 0.15, "voice": 0.15}


def _clamp(v, lo=0.0, hi=1.0):
    try:
        v = float(v)
    except Exception:
        return lo
    return max(lo, min(hi, v))


def _group_by_kind(entries: Sequence[Mapping]) -> dict:
    out: dict[str, list] = {}
    for e in entries or ():
        kind = str(e.get("kind") or "fact")
        out.setdefault(kind, []).append(e)
    return out


def _weights(*, combos, desire_delta, pending_boundaries, cold_triggered, verdict_allowed):
    w = dict(BASE_WEIGHTS)
    reasons = []
    # 1) 情绪强 → 关系/语气权重 +
    if combos:
        top = max(c["value"] for c in combos)
        if top >= 0.6:
            w["voice"] += 0.10
            w["memory"] -= 0.05
            reasons.append("情绪强→语气块")
    # 2) 暗涌扣押 → 主动/需求权重 +
    if desire_delta:
        pressure = sum(abs(v) for v in desire_delta.values())
        if pressure >= 0.15:
            w["cold"] += 0.10
            w["memory"] -= 0.05
            reasons.append("扣押重→冷启动入口")
    # 3) 边界未兑现 → 规则/钉子权重 +
    if pending_boundaries > 0:
        w["pins"] += 0.12
        w["memory"] -= 0.06
        w["cold"] -= 0.03
        reasons.append("边界挂账→钉子优先")
    # 4) 冷启动触发 → 钉子与冷启动合并额度
    if cold_triggered:
        w["cold"] += 0.08
        w["pins"] -= 0.04
        reasons.append("冷启动→入口合并")
    # 5) 允许主动开口 → 冷启动（"醒来先看旧事"）
    if verdict_allowed and cold_triggered:
        w["cold"] += 0.05
        reasons.append("可开口→旧事优先")
    total = sum(max(0.0, v) for v in w.values()) or 1.0
    w = {k: round(max(0.0, v) / total, 3) for k, v in w.items()}
    return w, reasons


def compose(
    *,
    emotions: Mapping | None = None,
    trust: float = 55.0,
    desire_dims: Mapping | None = None,
    desire_hours: float = 0.0,
    boundaries: Mapping | None = None,
    catalog_entries: Sequence[Mapping] = (),
    existing_ids: Sequence[str] = (),
    last_seen_hours: float | None = None,
    budget_chars: int = 2000,
    proactive: Mapping | None = None,
) -> dict:
    """一次算完所有影子信号，返回 {plan, chars, signals, shadow_line}。纯函数。"""
    combos = emotion_combo.compose(emotions or {}, trust)
    _, desire_delta = desire_shadow.coupled(desire_dims or {}, hours=desire_hours)
    bsum = boundary_ledger.summarise(boundaries or {})
    pending = int(bsum.get("passive", 0)) + int(bsum.get("active", 0))

    entries = list(catalog_entries or ())
    pins, pin_stats = pin_title.select_pins(entries)
    per_kind = _group_by_kind(entries)
    cold_triggered = cold_start_mod.triggered(last_seen_hours)
    cold = cold_start_mod.merge(per_kind, existing_ids) if cold_triggered else {
        "rows": [], "chars": 0, "by_kind": {}, "kinds": 0}

    verdict = desire_shadow.proactive_verdict(**(proactive or {}))
    w, reasons = _weights(
        combos=combos, desire_delta=desire_delta,
        pending_boundaries=pending, cold_triggered=cold_triggered,
        verdict_allowed=bool(verdict.get("allowed")),
    )

    need = {
        "profile": 300,
        "memory": 700,
        "pins": int(pin_stats.get("chars", 0)),
        "cold": int(cold.get("chars", 0)),
        "voice": 120,
    }
    # 预算够 → 各块拿满；不够 → 按权重水位线切，省下的回流给没拿满的块
    take = dict(need)
    if sum(need.values()) > budget_chars:
        remain = {k: v for k, v in need.items()}
        for _ in range(4):
            total = sum(remain.values())
            if total <= budget_chars:
                break
            for k in list(remain):
                cut_to = int(budget_chars * w[k])
                remain[k] = min(remain[k], max(cut_to, 0))
            over = sum(remain.values()) - budget_chars
            if over <= 0:
                break
            order = sorted(remain, key=lambda k: remain[k])
            for k in order:
                if over <= 0:
                    break
                drop = min(over, remain[k])
                remain[k] -= drop
                over -= drop
        take = remain

    plan = []
    used = 0
    for name in sorted(need, key=lambda k: (-w[k], k)):
        t = int(take.get(name, 0))
        plan.append({"block": name, "need": need[name], "take": t,
                     "cut": t < need[name], "weight": w[name]})
        used += t

    shadow = "%s%s %s %s %s" % (
        emotion_combo.shadow_line(combos),
        (" 扣押=%s" % ",".join("%s%+.2f" % (k, v) for k, v in sorted(desire_delta.items())[:3])) if desire_delta else "",
        ("边界=%d" % pending) if pending else "",
        ("冷启动=是" if cold_triggered else "冷启动=否"),
        ("主动=%s" % ("可" if verdict.get("allowed") else "否")),
    )
    return {
        "plan": plan,
        "chars": {"need_total": sum(need.values()), "budget": budget_chars,
                  "used": used, "over": sum(need.values()) > budget_chars},
        "signals": {
            "emotion_top": combos[0]["name"] if combos else "",
            "desire_pressure": round(sum(abs(v) for v in desire_delta.values()), 3),
            "pending_boundaries": pending,
            "cold_triggered": cold_triggered,
            "proactive_allowed": bool(verdict.get("allowed")),
            "links": reasons,
        },
        "shadow_line": "状态总线：" + shadow.strip(),
    }
