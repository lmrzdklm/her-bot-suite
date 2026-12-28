# -*- coding: utf-8 -*-
"""成本预算闸只读桥：读 cost_control 写入的 budget_state.json。

2026-12-27 预算闸联动：cost_control 在每次 LLM 请求前把「是否超限」写到
``<astrbot_data>/plugin_data/astrbot_plugin_cost_control/budget_state.json``。
长程记忆只读这个文件：超限时暂停记忆注入、并让插件内模型调用走额度闸兜底。
读不到/损坏/过期一律按「未超限」处理（fail-open，别把功能搞死）。
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

_REL = Path("plugin_data") / "astrbot_plugin_cost_control" / "budget_state.json"
DEFAULT_MAX_AGE = 86400.0


def state_path(data_root: str | Path) -> Path:
    return Path(data_root) / _REL


def _age_seconds(updated_at: str, now: datetime) -> float | None:
    text = str(updated_at or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return max(0.0, (now - stamp).total_seconds())
    except Exception:  # noqa: BLE001
        return None


def read_state(data_root: str | Path, *, max_age_seconds: float = DEFAULT_MAX_AGE,
               now: datetime | None = None) -> dict:
    """读成本预算状态；只认「超限/软限额且够新」的状态，其余都当未命中。

    2026-12-28 软限额：soft=真 表示用量到 soft_limit_pct%，此时调用方应只暂停
    后台/插件内调用，用户当下那条回复仍由 cost_control 按原有预算规则放行。
    """
    empty = {"exceeded": False, "soft": False, "soft_dim": "", "soft_metric": "",
             "soft_used": 0, "soft_limit": 0, "soft_ratio": 0,
             "dim": "", "metric": "", "note": "", "stale": False}
    try:
        raw = json.loads(state_path(data_root).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return empty
    if not isinstance(raw, dict):
        return empty
    exceeded = bool(raw.get("exceeded"))
    soft = bool(raw.get("soft"))
    if not exceeded and not soft:
        return empty
    age = _age_seconds(str(raw.get("updated_at") or ""), now or datetime.now(UTC))
    if age is not None and age > float(max_age_seconds):
        return dict(empty, stale=True)
    return {
        "exceeded": exceeded,
        "soft": soft,
        "soft_dim": str(raw.get("soft_dim") or ""),
        "soft_metric": str(raw.get("soft_metric") or ""),
        "soft_used": raw.get("soft_used") or 0,
        "soft_limit": raw.get("soft_limit") or 0,
        "soft_ratio": raw.get("soft_ratio") or 0,
        "dim": str(raw.get("dim") or ""),
        "metric": str(raw.get("metric") or ""),
        "note": str(raw.get("note") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "stale": False,
    }
