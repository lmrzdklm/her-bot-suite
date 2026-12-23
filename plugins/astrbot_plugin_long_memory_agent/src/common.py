# -*- coding: utf-8 -*-
"""跨模块通用小工具（2026-12-22 去重：原先散落在多个模块里的同名实现收拢到这里）。"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any


def to_int(value, default: int = 0) -> int:
    """把任意输入安全转成 int（坏输入用 default）。"""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def to_float(value, default: float = 0.0) -> float:
    """把任意输入安全转成 float（坏输入用 default）。"""
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)


def to_num(value, default=None) -> float | None:
    """任意输入 → float；坏输入/NaN/Inf 返回 default（默认 None）。"""
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return default if out != out or out in (float("inf"), float("-inf")) else out


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def row_get(row: Any, key: str, default: Any = "") -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return getattr(row, key, default)


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_PUNCT = re.compile(r"[\s，。；：、！？,.;:!?\"'“”‘’（）()【】\[\]…—\-~·]+")


def normalize_text(text: Any) -> str:
    return _PUNCT.sub("", str(text or "").lower())


def atomic_write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
