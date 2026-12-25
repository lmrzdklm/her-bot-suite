# -*- coding: utf-8 -*-
"""Auto Dream 日/周/月自省（2026-12-26 借 ProjectViVY 第 2/6 集）。

只产出「提案」交给审阅闸门，不直接改人格、记忆或配置：
- 日：昨天到今天记错了/被纠正/被评价的记录 → 提醒复查；
- 周（周一）：本周高频主题（被回忆最多的条目）→ 建议核对是否仍准确；
- 月（1 号）：本月记忆数量/新增/归档与低效用候选 → 建议清理。
纯函数，输入为统计字典，输出为 gate.submit 能用的 {source, preview, evidence}。
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

LEVELS = ("daily", "weekly", "monthly")


def period_key(level: str, now: Any = None) -> str:
    day = _as_date(now)
    level = str(level or "daily").lower()
    if level == "weekly":
        iso = day.isocalendar()
        return "W%s%02d" % (iso[0], iso[1])
    if level == "monthly":
        return day.strftime("%Y-%m")
    return day.strftime("%Y-%m-%d")


def due(level: str, now: Any = None, last_key: str = "") -> bool:
    """今天是否该跑该级别；last_key 为上次已跑 period_key。"""
    day = _as_date(now)
    level = str(level or "daily").lower()
    if level == "weekly" and day.weekday() != 0:
        return False
    if level == "monthly" and day.day != 1:
        return False
    return period_key(level, day) != str(last_key or "")


def _as_date(now: Any) -> _dt.date:
    if isinstance(now, _dt.datetime):
        return now.date()
    if isinstance(now, _dt.date):
        return now
    if now is None:
        return _dt.date.today()
    try:
        return _dt.date.fromisoformat(str(now)[:10])
    except Exception:
        return _dt.date.today()


def _top_text(items: Any) -> str:
    parts = []
    for item in (items or [])[:5]:
        if isinstance(item, dict):
            subj = str(item.get("subject") or item.get("topic") or "").strip()
            count = item.get("count")
            if subj:
                parts.append("%s×%s" % (subj, count) if count is not None else subj)
        else:
            text = str(item).strip()
            if text:
                parts.append(text)
    return "、".join(parts)


def build_proposals(level: str, stats: Any, now: Any = None) -> list[dict]:
    """按级别从统计里生成提案；没有可说的就不提（返回空）。"""
    level = str(level or "daily").lower()
    stats = stats if isinstance(stats, dict) else {}
    key = period_key(level, now)
    proposals: list[dict] = []
    if level == "daily":
        corrections = int(stats.get("corrections") or 0)
        downs = int(stats.get("feedback_down") or 0)
        fails = int(stats.get("utility_fail") or 0)
        if corrections or downs or fails:
            preview = ("今日记忆复查：修订 %d 条、被纠正 %d 次、使用失败 %d 条"
                       % (corrections, downs, fails))
            proposals.append({
                "type": "dream_proposal", "source": "auto_dream_daily",
                "preview": preview[:220],
                "evidence": {"level": level, "period": key,
                             "stats": {"corrections": corrections,
                                       "feedback_down": downs,
                                       "utility_fail": fails},
                             "suggestion": "睡前/闲时看一眼最近的修订记录与失败记忆，"
                                           "确有不准确的下次用 memory_edit 提修订或遗忘"},
            })
        return proposals
    if level == "weekly":
        top = _top_text(stats.get("top_recalled"))
        if top:
            proposals.append({
                "type": "dream_proposal", "source": "auto_dream_weekly",
                "preview": ("本周高频记忆：%s（建议核对是否仍准确）" % top)[:220],
                "evidence": {"level": level, "period": key,
                             "top_recalled": list(stats.get("top_recalled") or [])[:10],
                             "suggestion": "高频被想起的记忆更容易过时；核对后可用 memory_edit 修订"},
            })
        return proposals
    if level == "monthly":
        total = int(stats.get("active_count") or 0)
        added = int(stats.get("added") or 0)
        pruned = int(stats.get("prune_candidates") or 0)
        if total or added or pruned:
            preview = ("本月记忆盘点：在用 %d 条、本月新增 %d 条、低效用候选 %d 条"
                       % (total, added, pruned))
            proposals.append({
                "type": "dream_proposal", "source": "auto_dream_monthly",
                "preview": preview[:220],
                "evidence": {"level": level, "period": key,
                             "stats": {"active_count": total, "added": added,
                                       "prune_candidates": pruned},
                             "suggestion": "低效用候选请看 /longmem review，"
                                           "确认无用的再走 memory_edit forget"},
            })
        return proposals
    return proposals
