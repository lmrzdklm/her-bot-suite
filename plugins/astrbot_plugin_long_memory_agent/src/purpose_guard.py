from .common import to_num as _num
# -*- coding: utf-8 -*-
"""目的机制护栏：借 SurfCore purpose-engine 的 风险维 / 载体互斥 / 回执看门狗（纯逻辑）。

SurfCore 把「为什么开口」拆成 purpose + carrier（载体：私聊/群聊/说说）+ risk 三层，
并给每条主动投递登记 20 分钟回执看门狗：没等到回应就判 no_receipt、从待回执表丢弃，
避免自说自话。本模块只做纯规则：不读库、不联网、不 sleep、不 import 插件内其它模块，
所有函数对非法入参容错不抛异常；risk 高只建议本轮 hold，dampen 只调低不归零。
"""
from typing import Any, Mapping

_W_UNANSWERED, _CAP_UNANSWERED = 0.18, 3   # 连续未回：每次 +0.18，最多计 3 次
_W_REJECT, _CAP_REJECT = 0.05, 4           # 连续被拒：每次 +0.05，最多计 4 次
_W_CARRIER_FAIL, _CAP_CARRIER_FAIL = 0.15, 2  # 载体连败：每次 +0.15，最多计 2 次
_W_SENSITIVE = 0.35                        # 敏感话题
_HOLD_THRESHOLD = 0.85                     # 达到就建议本轮不开口




def _streak(value: Any, cap: int) -> int:
    """连续次数 → 非负整数并封顶（负数/坏输入当 0）。"""
    num = _num(value)
    return 0 if num is None else max(0, min(int(num), int(cap)))


def risk_score(*, unanswered_streak: int = 0, reject_streak: int = 0,
               quiet_in_min: float | None = None, carrier_fail_streak: int = 0,
               sensitive: bool = False) -> dict:
    """算这一轮开口的风险分与是否建议 hold。

    权重：未回每次 +0.18（最多3）；被拒每次 +0.05（最多4）；距安静时段 None=不适用、
    <=0 分钟 +0.30、<=30 +0.25、<=60 +0.12；载体连败每次 +0.15（最多2）；敏感 +0.35。
    返回 {risk, factors, hold, note}；risk 截断 [0,1] 保留两位；hold = risk >= 0.85。
    """
    factors: list[str] = []
    score = 0.0
    try:
        unanswered = _streak(unanswered_streak, _CAP_UNANSWERED)
        if unanswered:
            score += unanswered * _W_UNANSWERED
            factors.append("连续未回 %d 次" % unanswered)
        rejected = _streak(reject_streak, _CAP_REJECT)
        if rejected:
            score += rejected * _W_REJECT
            factors.append("连续被拒 %d 次" % rejected)
        quiet = _num(quiet_in_min)
        if quiet is not None:
            if quiet <= 0:
                score += 0.30
                factors.append("已进入安静时段")
            elif quiet <= 30:
                score += 0.25
                factors.append("约 %d 分钟后进入安静时段" % int(quiet))
            elif quiet <= 60:
                score += 0.12
                factors.append("约 %d 分钟后进入安静时段" % int(quiet))
        carrier_fail = _streak(carrier_fail_streak, _CAP_CARRIER_FAIL)
        if carrier_fail:
            score += carrier_fail * _W_CARRIER_FAIL
            factors.append("载体连续失败 %d 次" % carrier_fail)
        if bool(sensitive):
            score += _W_SENSITIVE
            factors.append("敏感话题")
    except Exception:  # 纯逻辑模块不抛异常
        score, factors = 0.0, []
    risk = round(max(0.0, min(1.0, score)), 2)
    hold = risk >= _HOLD_THRESHOLD
    note = "风险 %.2f → %s" % (risk, "建议本轮不开口" if hold else "可正常评估")
    if factors:
        note += "（%s）" % "、".join(factors)
    return {"risk": risk, "factors": factors, "hold": hold, "note": note}


def dampen(weight: float, risk: float) -> float:
    """按风险调低开口权重：weight*(1-risk)，截断 [0.02, 1.0] 保留三位；坏入参容错。"""
    try:
        weight_value = _num(weight)
        risk_value = _num(risk)
        weight_value = 0.0 if weight_value is None else weight_value
        risk_value = 0.0 if risk_value is None else max(0.0, min(1.0, risk_value))
        return round(max(0.02, min(1.0, weight_value * (1.0 - risk_value))), 3)
    except Exception:
        return 0.02


def pick_carrier(*, preferred: str, used: dict[str, float], now: float,
                 gap: float = 1800.0,
                 candidates: tuple[str, ...] = ("private", "group", "qzone")) -> dict:
    """载体互斥：同一载体 gap 秒内被任何目标用过就不可用；优先 preferred，否则按
    candidates 顺序回退，全占满 → None。未来时间（ts > now）按可用处理。

    返回 {carrier, excluded, fallback, note}；excluded={载体: 上次使用时间}；
    fallback = 选中的不是 preferred（未选中时为 False）。
    """
    now_ts = _num(now)
    now_ts = 0.0 if now_ts is None else now_ts
    gap_s = _num(gap)
    gap_s = 0.0 if gap_s is None else max(0.0, gap_s)
    used_map = used if isinstance(used, Mapping) else {}
    pref = str(preferred or "").strip()
    order: list[str] = [pref] if pref else []
    if isinstance(candidates, (list, tuple)):
        for item in candidates:
            name = str(item or "").strip()
            if name and name not in order:
                order.append(name)
    excluded: dict[str, float] = {}
    for name in order:
        ts = _num(used_map.get(name))
        if ts is not None and ts <= now_ts and now_ts - ts < gap_s:
            excluded[name] = ts
    carrier: str | None = pref if pref and pref not in excluded else None
    if carrier is None:
        carrier = next((name for name in order if name not in excluded), None)
    fallback = bool(carrier is not None and pref and carrier != pref)
    if carrier is None:
        note = "载体全在冷却（%s），本轮不开口" % "、".join(excluded) if excluded else "没有可用载体"
    elif fallback:
        note = "首选 %s 冷却中（上次 %.0f），回退到 %s" % (pref, excluded[pref], carrier)
    else:
        note = "载体 %s 可用" % carrier
    return {"carrier": carrier, "excluded": excluded, "fallback": fallback, "note": note}


def watchdog(pending: dict[str, dict], *, now: float, timeout: float = 1200.0,
             answered: tuple[str, ...] | list[str] = ()) -> dict:
    """20 分钟回执看门狗：待回执表分成 已回 / 超时 / 仍等 三档并给 drop 动作。

    pending 形如 {id: {"ts","purpose","carrier","scope"}}（多余字段忽略），answered 是
    已等到回应的 id。已回 → drop/answered；超时（now-ts>=timeout 且没回，或 ts 非法）
    → drop/no_receipt；其余 alive。返回 {answered, expired, alive, actions}，不改输入。
    """
    try:
        answered_ids = {str(item) for item in (answered or ()) if item}
    except Exception:
        answered_ids = set()
    now_ts = _num(now)
    now_ts = 0.0 if now_ts is None else now_ts
    timeout_s = _num(timeout)
    timeout_s = 1200.0 if timeout_s is None or timeout_s <= 0 else timeout_s
    answered_out: list[str] = []
    expired: list[str] = []
    alive: list[str] = []
    actions: list[dict] = []
    rows = pending if isinstance(pending, Mapping) else {}
    for entry_id, row in rows.items():
        key = str(entry_id)
        if key in answered_ids:
            answered_out.append(key)
            actions.append({"entry": key, "action": "drop", "reason": "answered"})
            continue
        ts = _num(row.get("ts")) if isinstance(row, Mapping) else None
        if ts is None or now_ts - ts >= timeout_s:
            expired.append(key)
            actions.append({"entry": key, "action": "drop", "reason": "no_receipt"})
        else:
            alive.append(key)
    return {"answered": answered_out, "expired": expired,
            "alive": alive, "actions": actions}


def summary_line(result: dict) -> str:
    """一行中文汇总：长程记忆：回执看门狗 等 2 / 超时 1（共 3）；全空也能返回。"""
    try:
        data = result if isinstance(result, Mapping) else {}
        counts = [len(data.get(name) or ()) if isinstance(
            data.get(name), (list, tuple, set, frozenset)) else 0
            for name in ("alive", "expired", "answered")]
        alive, expired, answered = counts
        return "长程记忆：回执看门狗 等 %d / 超时 %d（共 %d）" % (
            alive, expired, alive + expired + answered)
    except Exception:
        return "长程记忆：回执看门狗 等 0 / 超时 0（共 0）"
