# -*- coding: utf-8 -*-
"""同键矛盾裁决（D，借 QingyiPersonal `claim_conflicts` 的最小版）。

原则来自那边：**只产裁决记录，绝不覆盖/删除旧值**。谁对谁错由人或后续巩固决定，
这里只回答「这条新值和同键旧值相不相容、属于哪类」。

键 = subject + kind（用 catalog_entries 现成的两列，不改表结构）。
纯函数：不读写库、不调模型。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 真值域不相容（数字对不上、日期对不上）才算 contradiction；
# 偏好/口味这类天然多值 → coexist；其余判不准的落 unclear，不硬判。
CONFLICT_DDL = """
CREATE TABLE IF NOT EXISTS claim_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_id TEXT,
    subject TEXT NOT NULL,
    predicate_kind TEXT NOT NULL,
    old_entry_id TEXT,
    old_value TEXT,
    new_value TEXT,
    verdict TEXT NOT NULL,
    reason_code TEXT,
    created_at TEXT
)
"""
CONFLICT_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_claim_conflicts_key "
    "ON claim_conflicts(subject, predicate_kind)"
)

_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_DATE = re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})")
_WS = re.compile(r"\s+")

COEXIST_KINDS = {"preference", "topic", "joke"}


def _norm(value: Any) -> str:
    return _WS.sub("", str(value or ""))


def _verdict(kind: str, old_value: str, new_value: str) -> tuple[str, str] | None:
    if _norm(old_value) == _norm(new_value):
        return None                      # 同值不是冲突
    if kind in COEXIST_KINDS:
        return ("coexist", "multi_value_kind")
    old_date, new_date = _DATE.search(old_value), _DATE.search(new_value)
    if old_date and new_date:
        return ("contradiction" if old_date.groups() != new_date.groups()
                else "historical_change", "date_field")
    old_nums = _NUM.findall(old_value)
    new_nums = _NUM.findall(new_value)
    if old_nums and new_nums:
        if set(old_nums) & set(new_nums):
            return ("historical_change", "number_overlap")   # 有共同数字，多半是补充
        return ("contradiction", "number_mismatch")
    return ("unclear", "needs_semantics")


def detect_conflict(subject: str, kind: str, new_value: str,
                    old_rows: Iterable[Any]) -> list[dict[str, Any]]:
    """返回 [{old_entry_id, old_value, new_value, verdict, reason_code}]，无冲突返回 []。"""
    out: list[dict[str, Any]] = []
    for row in old_rows or ():
        try:
            old_value = str(row["value"] or "")
        except (KeyError, IndexError, TypeError):
            old_value = str(getattr(row, "value", "") or "")
        judged = _verdict(str(kind or "").lower(), old_value, str(new_value or ""))
        if not judged:
            continue
        verdict, reason = judged
        entry_id = ""
        try:
            entry_id = str(row["entry_id"] or "")
        except (KeyError, IndexError, TypeError):
            entry_id = str(getattr(row, "entry_id", "") or "")
        out.append({
            "old_entry_id": entry_id,
            "old_value": old_value[:400],
            "new_value": str(new_value or "")[:400],
            "verdict": verdict,
            "reason_code": reason,
            "subject": str(subject or "")[:200],
            "predicate_kind": str(kind or "").lower(),
        })
    return out
