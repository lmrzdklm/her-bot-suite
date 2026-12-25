# -*- coding: utf-8 -*-
"""记忆效用回填（2026-12-26 借 33 JitRL / 22 EvolveR / 29 SE-GA）。

- 记忆被真正用掉之后回填结果：success（帮上了）/ partial（部分有用）/ fail（误导了）。
- 成功累积效用加分，失败累积扣分；部分成功也记为弱正样本（SE-GA）。
- 同时给出「成功原则 / 警示原则」标签（EvolveR），供清理与复盘；
- 低效用只列清理候选，进审阅闸门，不自动删除。
纯函数，不碰数据库；存取在 storage。
"""
from __future__ import annotations

from typing import Any

OUTCOMES = ("success", "partial", "fail")
_VALUE = {"success": 1.0, "partial": 0.5, "fail": -1.0}


def normalize_outcome(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in _VALUE:
        return text
    if text in {"ok", "good", "up", "true", "1", "useful"}:
        return "success"
    if text in {"down", "bad", "wrong", "false", "0", "misled"}:
        return "fail"
    return "partial"


def outcome_score(outcome: Any) -> float:
    return float(_VALUE.get(normalize_outcome(outcome), 0.0))


def utility_score(success: int, partial: int, fail: int) -> float:
    """按使用结果算效用分，范围约 [-1, 1]；有平滑，样本少不极端。"""
    s, p, f = max(0, int(success)), max(0, int(partial)), max(0, int(fail))
    total = s + p + f
    if total <= 0:
        return 0.0
    raw = (s + 0.5 * p - f) / (total + 2.0)
    return round(max(-1.0, min(1.0, raw)), 4)


def utility_bonus(stats: Any) -> float:
    """检索加分：有正向效用才加，负面扣分封顶 -0.5，不压过词法命中。"""
    if not isinstance(stats, dict):
        return 0.0
    score = utility_score(stats.get("success", 0), stats.get("partial", 0),
                          stats.get("fail", 0))
    return round(max(-0.5, min(1.0, score * 1.5)) * 2.0, 4)


def principle(stats: Any) -> str:
    """EvolveR：成功原则 / 警示原则 / 中性。"""
    if not isinstance(stats, dict):
        return "neutral"
    s = int(stats.get("success", 0))
    f = int(stats.get("fail", 0))
    if s > f and s > 0:
        return "success"
    if f > s and f > 0:
        return "warning"
    return "neutral"


def prune_candidates(rows: Any, min_fail: int = 2, max_utility: float = 0.0) -> list[dict]:
    """低效用清理候选：失败至少 min_fail 次且效用不高于 max_utility。"""
    out: list[dict] = []
    for row in rows or ():
        try:
            entry_id = str(row["entry_id"])
            s = int(row["success"] or 0)
            p = int(row["partial"] or 0)
            f = int(row["fail"] or 0)
        except Exception:
            continue
        score = utility_score(s, p, f)
        if f >= min_fail and score <= max_utility:
            out.append({"entry_id": entry_id, "subject": str(row["subject"] or ""),
                        "success": s, "partial": p, "fail": f,
                        "utility": score, "principle": principle(
                            {"success": s, "partial": p, "fail": f})})
    out.sort(key=lambda x: (x["utility"], -x["fail"], x["entry_id"]))
    return out
