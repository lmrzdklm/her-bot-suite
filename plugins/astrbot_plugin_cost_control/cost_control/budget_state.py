# -*- coding: utf-8 -*-
"""把成本预算的实时判定写成一份小状态文件，供其他插件只读联动。

2026-12-27 预算闸联动：cost_control 在每次 LLM 请求前判定预算后，把「是否超限」
落到本插件数据目录的 ``budget_state.json``；长程记忆插件读取它，超限时降级/暂停
记忆注入与插件内模型调用。只写一个很小的 JSON，任何失败都不影响主流程。
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime

STATE_FILENAME = "budget_state.json"


def build_state(result: dict | None, *, now: datetime | None = None) -> dict:
    """把 check_budget 的返回值压成一份可共享的小状态（纯函数）。"""
    result = result if isinstance(result, dict) else {}
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    return {
        "exceeded": bool(result.get("exceeded")),
        "soft": bool(result.get("soft")),
        "soft_dim": str(result.get("soft_dim") or ""),
        "soft_metric": str(result.get("soft_metric") or ""),
        "soft_used": result.get("soft_used") if result.get("soft_used") is not None else 0,
        "soft_limit": result.get("soft_limit") if result.get("soft_limit") is not None else 0,
        "soft_ratio": result.get("soft_ratio") if result.get("soft_ratio") is not None else 0,
        "dim": str(result.get("dim") or ""),
        "on_exceeded": str(result.get("on_exceeded") or ""),
        "metric": str(result.get("metric") or ""),
        "used": result.get("used") if result.get("used") is not None else 0,
        "limit": result.get("limit") if result.get("limit") is not None else 0,
        "currency": str(result.get("currency") or ""),
        "note": str(result.get("note") or ""),
        "updated_at": stamp.isoformat(),
        "day": stamp.date().isoformat(),
    }


def write_state(data_dir: str | os.PathLike, result: dict | None) -> bool:
    """原子写入状态文件；失败返回 False（调用方静默忽略）。"""
    try:
        state = build_state(result)
        root = os.fspath(data_dir)
        os.makedirs(root, exist_ok=True)
        path = os.path.join(root, STATE_FILENAME)
        fd, tmp = tempfile.mkstemp(prefix=".budget-", suffix=".tmp", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except Exception:  # noqa: BLE001 - 联动状态写失败不能影响预算主流程
        return False


def read_state(data_dir: str | os.PathLike) -> dict | None:
    """读回状态文件；不存在或损坏返回 None。"""
    try:
        path = os.path.join(os.fspath(data_dir), STATE_FILENAME)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None
