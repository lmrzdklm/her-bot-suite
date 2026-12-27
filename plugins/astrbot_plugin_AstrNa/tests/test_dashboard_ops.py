# -*- coding: utf-8 -*-
"""运营快照数据组装测试：临时目录构造 budget_state 与 memory.db。"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

from astrna.modules.dashboard_ops import build_ops_snapshot


def _make_cost(data_root, payload):
    path = data_root / "plugin_data" / "astrbot_plugin_cost_control"
    path.mkdir(parents=True)
    (path / "budget_state.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _make_memory_db(data_root, rows, usage_rows):
    path = data_root / "plugin_data" / "astrbot_plugin_long_memory_agent"
    path.mkdir(parents=True)
    conn = sqlite3.connect(path / "memory.db")
    try:
        conn.execute(
            "CREATE TABLE recall_usage_log("
            "created_at TEXT, used INTEGER, "
            "fragment_tokens INTEGER, reply_tokens INTEGER)"
        )
        conn.executemany(
            "INSERT INTO recall_usage_log(created_at, used, fragment_tokens, reply_tokens) "
            "VALUES(?, ?, ?, ?)",
            rows,
        )
        conn.execute(
            "CREATE TABLE usage_stats("
            "day TEXT, calls INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER)"
        )
        conn.executemany(
            "INSERT INTO usage_stats(day, calls, prompt_tokens, completion_tokens) "
            "VALUES(?, ?, ?, ?)",
            usage_rows,
        )
        conn.commit()
    finally:
        conn.close()


def test_build_ops_snapshot_reads_cost_and_recall(tmp_path):
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    _make_cost(
        tmp_path,
        {
            "exceeded": True,
            "dim": "money",
            "on_exceeded": "downgrade",
            "metric": "cost",
            "used": 12.5,
            "limit": 10,
            "note": "今日已超预算",
            "updated_at": "2026-12-27T11:59:00+00:00",
            "day": "2026-12-27",
        },
    )
    recent = (now - timedelta(days=2)).isoformat()
    old = (now - timedelta(days=10)).isoformat()
    _make_memory_db(
        tmp_path,
        rows=[
            (recent, 1, 30, 20),
            (recent, 0, 10, 0),
            (recent, 1, 5, 7),
            (old, 1, 999, 999),
        ],
        usage_rows=[
            ("2026-12-27", 2, 100, 50),
            ("2026-12-27", 3, 200, 60),
            ("2026-12-26", 7, 700, 700),
        ],
    )

    snapshot = build_ops_snapshot(tmp_path, now=now)

    assert snapshot["cost"]["exceeded"] is True
    assert snapshot["cost"]["dim"] == "money"
    assert snapshot["recall"] == {
        "days": 7,
        "rows": 3,
        "used": 2,
        "tokens": 72,
        "today_calls": 5,
        "today_prompt_tokens": 300,
        "today_completion_tokens": 110,
    }
    assert snapshot["generated_at"] == "2026-12-27T12:00:00+00:00"


def test_build_ops_snapshot_missing_everything_is_empty(tmp_path):
    snapshot = build_ops_snapshot(tmp_path, now=datetime(2026, 12, 27, tzinfo=UTC))
    assert snapshot["cost"] is None
    assert snapshot["recall"] == {
        "days": 7,
        "rows": 0,
        "used": 0,
        "tokens": 0,
        "today_calls": 0,
        "today_prompt_tokens": 0,
        "today_completion_tokens": 0,
    }


def test_build_ops_snapshot_tolerates_missing_columns_and_bad_json(tmp_path):
    # 损坏的 budget_state.json 必须当作 null，而不是抛异常。
    cost_dir = tmp_path / "plugin_data" / "astrbot_plugin_cost_control"
    cost_dir.mkdir(parents=True)
    (cost_dir / "budget_state.json").write_text("{not json", encoding="utf-8")

    # 旧库 recall_usage_log 缺 tokens 列、usage_stats 缺列：都按 0。
    db_dir = tmp_path / "plugin_data" / "astrbot_plugin_long_memory_agent"
    db_dir.mkdir(parents=True)
    conn = sqlite3.connect(db_dir / "memory.db")
    try:
        conn.execute(
            "CREATE TABLE recall_usage_log(created_at TEXT, used INTEGER)"
        )
        conn.execute(
            "INSERT INTO recall_usage_log(created_at, used) "
            "VALUES(datetime('now', '-1 days'), 1)"
        )
        conn.execute(
            "CREATE TABLE usage_stats(day TEXT, calls INTEGER)"
        )
        conn.commit()
    finally:
        conn.close()

    snapshot = build_ops_snapshot(tmp_path)
    assert snapshot["cost"] is None
    assert snapshot["recall"]["rows"] == 0
    assert snapshot["recall"]["tokens"] == 0
    assert snapshot["recall"]["today_calls"] == 0


def test_build_ops_snapshot_none_data_root():
    snapshot = build_ops_snapshot(None)
    assert snapshot["cost"] is None
    assert snapshot["recall"]["rows"] == 0
    assert isinstance(snapshot["generated_at"], str)
