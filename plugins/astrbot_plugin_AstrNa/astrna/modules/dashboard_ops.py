# -*- coding: utf-8 -*-
"""功能控制台「运营快照」：只读汇总 cost_control 预算与 long_memory 用量。

2026-12-27：给 AstrNa 功能控制台加一块只读信息区，读取其他插件已经落盘的
状态文件 / SQLite 表。这里只读、不写、不抛异常；任何缺文件/缺表/缺列都按
空值（cost=None、数值 0）处理，避免拖垮控制台。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

_COST_PLUGIN_DIR = "astrbot_plugin_cost_control"
_RECALL_PLUGIN_DIR = "astrbot_plugin_long_memory_agent"
_BUDGET_FILENAME = "budget_state.json"
_MEMORY_DB_FILENAME = "memory.db"
RECALL_DAYS = 7


def _empty_recall() -> dict:
    return {
        "days": RECALL_DAYS,
        "rows": 0,
        "used": 0,
        "tokens": 0,
        "today_calls": 0,
        "today_prompt_tokens": 0,
        "today_completion_tokens": 0,
    }


def resolve_data_root() -> Path | None:
    """解析 AstrBot 数据目录；导入失败或不可用时返回 None。"""
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        return Path(get_astrbot_data_path())
    except Exception:  # noqa: BLE001 - 无 AstrBot 环境时只读面板降级为空
        return None


def read_budget_state(data_root: Path | str | None) -> dict | None:
    """读 cost_control 写出的 budget_state.json；不存在/损坏返回 None。"""
    if data_root is None:
        return None
    try:
        path = (
            Path(data_root)
            / "plugin_data"
            / _COST_PLUGIN_DIR
            / _BUDGET_FILENAME
        )
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - 只读面板不能因预算文件异常而失败
        return None


def _to_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2.0)


def read_recall_usage(
    data_root: Path | str | None,
    *,
    now: datetime | None = None,
) -> dict:
    """汇总 long_memory 近 7 天召回与今日调用；缺库/缺表/缺列按 0。"""
    result = _empty_recall()
    if data_root is None:
        return result
    db_path = (
        Path(data_root)
        / "plugin_data"
        / _RECALL_PLUGIN_DIR
        / _MEMORY_DB_FILENAME
    )
    if not db_path.is_file():
        return result

    today = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%d")
    conn = None
    try:
        conn = _connect_readonly(db_path)
        # 近 7 天召回回填：created_at 为 UTC ISO 字符串，直接与 SQLite 时间比较。
        try:
            row = conn.execute(
                "SELECT COUNT(*), "
                "COALESCE(SUM(used), 0), "
                "COALESCE(SUM(COALESCE(fragment_tokens, 0) "
                "+ COALESCE(reply_tokens, 0)), 0) "
                "FROM recall_usage_log "
                "WHERE created_at >= datetime('now', '-7 days')"
            ).fetchone()
            if row:
                result["rows"] = _to_int(row[0])
                result["used"] = _to_int(row[1])
                result["tokens"] = _to_int(row[2])
        except sqlite3.Error:
            pass
        # 今日用量：usage_stats 可能按 scope_id 多行，统一求和。
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(calls), 0), "
                "COALESCE(SUM(prompt_tokens), 0), "
                "COALESCE(SUM(completion_tokens), 0) "
                "FROM usage_stats WHERE day = ?",
                (today,),
            ).fetchone()
            if row:
                result["today_calls"] = _to_int(row[0])
                result["today_prompt_tokens"] = _to_int(row[1])
                result["today_completion_tokens"] = _to_int(row[2])
        except sqlite3.Error:
            pass
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return result


def build_ops_snapshot(
    data_root: Path | str | None,
    *,
    now: datetime | None = None,
) -> dict:
    """组装运营快照响应（纯函数，数据根目录可注入，便于测试）。"""
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    return {
        "cost": read_budget_state(data_root),
        "recall": read_recall_usage(data_root, now=stamp),
        "generated_at": stamp.isoformat(),
    }
