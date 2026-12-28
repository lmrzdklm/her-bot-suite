# -*- coding: utf-8 -*-
"""记忆体检（2026-12-17，借 dsh-plastic-memory 的“定期找问题→给方案→人确认→可撤销”）。

只读扫描 + 生成提案，不直接改库：
- 重复：同 kind+subject，值相同或高度相似 → 提议归档旧的那条（fact_archive）；
- 矛盾：复用 conflicts._verdict，判出 contradiction → 提议用新值取代旧值（fact_supersede）；
- 过时：长期未确认、低重要度、非 must_remember → 提议归档（fact_archive）。

审批与撤销走现有 review_gate / /longmem review ok|no，落库前已有每日快照可回滚。
纯函数，可单测；任何异常由调用方吞掉，不影响记忆主链路。
"""
from __future__ import annotations
from .common import row_get as _row_get

import datetime as dt
import os
import re
from difflib import SequenceMatcher
from typing import Any, Iterable, Mapping

from . import conflicts as _conflicts
from .noise_filter import is_noise as _is_noise, is_bot_self as _is_bot_self

ENABLED = os.environ.get("DSH_MEMORY_HEALTH", "1") != "0"
MAX_PROPOSALS = 5
STALE_DAYS = 365
DUP_RATIO = 0.88
STALE_IMPORTANCE_MAX = 0.4

_PUNCT = re.compile(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]+")


def _norm(text: Any) -> str:
    return _PUNCT.sub("", str(text or "")).lower()


def _parse_ts(value: Any) -> dt.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        moment = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment




def _entry(row: Any) -> dict[str, Any]:
    return {
        "entry_id": str(_row_get(row, "entry_id", "") or ""),
        "scope_id": str(_row_get(row, "scope_id", "") or ""),
        "kind": str(_row_get(row, "kind", "") or "").lower(),
        "subject": str(_row_get(row, "subject", "") or ""),
        "value": str(_row_get(row, "value", "") or ""),
        "confidence": float(_row_get(row, "confidence", 0.5) or 0.5),
        "importance": float(_row_get(row, "importance", 0.5) or 0.5),
        "updated_at": str(_row_get(row, "updated_at", "") or ""),
        "last_confirmed_at": str(_row_get(row, "last_confirmed_at", "") or ""),
        "recall_count": int(_row_get(row, "recall_count", 0) or 0),
        "layer": str(_row_get(row, "layer", "") or ""),
    }


def _pair_duplicate(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["kind"] != b["kind"] or _norm(a["subject"]) != _norm(b["subject"]):
        return False
    va, vb = _norm(a["value"]), _norm(b["value"])
    if not va or not vb:
        return False
    if va == vb:
        return True
    if min(len(va), len(vb)) < 8:
        return False
    return SequenceMatcher(None, va, vb).ratio() >= DUP_RATIO


def _entry_is_rule_noise(entry: Mapping[str, Any]) -> bool:
    """按主人的记忆规则：群娱乐噪声（签到/抽卡/积分…）与机器人自身运行细节都不记。"""
    subject = str(entry.get("subject") or "")
    value = str(entry.get("value") or "")
    return (_is_noise(subject) or _is_noise(value)
            or _is_bot_self(subject) or _is_bot_self(value))


def _rule_noise_proposal(entries: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """把命中规则噪声的旧条目收成一张总票（一次审阅清一批），不再逐条塞普通提案。"""
    ids = [str(e.get("entry_id") or "") for e in entries if str(e.get("entry_id") or "")]
    if not ids:
        return None
    return {
        "type": "rule_archive",
        "source": "memory_health:rule_noise",
        "preview": "规则清理：%d 条群娱乐/机器人自身信息（签到/抽卡/积分/插件/接口/日志等，规则定不记）"
                   % len(ids),
        "evidence": {"entry_ids": ids[:500], "reason": "noise_rule", "count": len(ids)},
    }


def scan(rows: Iterable[Any], *, now: dt.datetime | None = None,
         max_items: int = MAX_PROPOSALS, stale_days: int = STALE_DAYS,
         dup_similarity: float = DUP_RATIO) -> list[dict[str, Any]]:
    """返回提案列表 [{type, source, preview, evidence}]。

    规则联动（2026-12-17）：先按 noise_filter 把触犯「群娱乐噪声不记」的旧条目
    拆出来，收成一张 rule_archive 总票；重复/矛盾/过时提案只在合规条目里找，
    最多 max_items 条。规则总票不占普通提案名额（两张都可能有）。
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    entries = [_entry(row) for row in rows or ()]
    entries = [e for e in entries if e["entry_id"]]
    entries.sort(key=lambda e: e["updated_at"], reverse=True)

    noise_entries = [e for e in entries if _entry_is_rule_noise(e)]
    entries = [e for e in entries if not _entry_is_rule_noise(e)]

    proposals: list[dict[str, Any]] = []
    rule_ticket = _rule_noise_proposal(noise_entries)
    if rule_ticket is not None:
        proposals.append(rule_ticket)
    ordinary_start = len(proposals)
    seen_keys: set[tuple[str, str]] = set()

    def _add(kind: str, source: str, preview: str, evidence: dict[str, Any]) -> None:
        key = (kind, str(evidence.get("entry_id") or ""))
        if key in seen_keys:
            return
        seen_keys.add(key)
        proposals.append({"type": kind, "source": source,
                          "preview": preview[:220], "evidence": evidence})

    # 1) 重复 / 矛盾：同 kind+subject 分组（O(n^2) 只在组内）
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in entries:
        groups.setdefault((item["kind"], _norm(item["subject"])), []).append(item)
    for _key, group in groups.items():
        if len(group) < 2:
            continue
        # 组内按时间新→旧，第一条保留
        keep = group[0]
        for old in group[1:]:
            if len(proposals) - ordinary_start >= max_items:
                break
            if keep["value"] and old["value"]:
                if _pair_duplicate(keep, old) or SequenceMatcher(
                        None, _norm(keep["value"]), _norm(old["value"])).ratio() >= dup_similarity:
                    _add(
                        "fact_archive",
                        source="memory_health:duplicate",
                        preview="重复记忆：%s / %s" % (
                            keep["subject"][:24], old["value"][:70]),
                        evidence={
                            "entry_id": old["entry_id"],
                            "keep_entry_id": keep["entry_id"],
                            "reason": "duplicate_of_%s" % keep["entry_id"],
                        },
                    )
                    continue
                similarity = SequenceMatcher(
                    None, _norm(keep["value"]), _norm(old["value"])).ratio()
                # 只有「句式很像、只差数字/日期」才当矛盾；同主题两件不相干的事不算
                verdict = (_conflicts._verdict(keep["kind"], old["value"], keep["value"])
                           if similarity >= 0.55 else None)
                if verdict and verdict[0] == "contradiction":
                    _add(
                        "fact_supersede",
                        source="memory_health:contradiction",
                        preview="矛盾记忆：%s 旧「%s」→ 新「%s」" % (
                            keep["subject"][:20], old["value"][:50], keep["value"][:50]),
                        evidence={
                            "entry_id": old["entry_id"],
                            "subject": keep["subject"],
                            "value": keep["value"],
                            "reason": "contradiction:%s" % (verdict[1] or ""),
                        },
                    )

    # 2) 过时：很久没确认/更新、低重要、非 must_remember
    stale_cutoff = now - dt.timedelta(days=max(1, int(stale_days)))
    for item in entries:
        if len(proposals) - ordinary_start >= max_items:
            break
        if item["layer"] == "must_remember":
            continue
        if item["importance"] > STALE_IMPORTANCE_MAX:
            continue
        stamp = _parse_ts(item["last_confirmed_at"] or item["updated_at"])
        if stamp is None or stamp >= stale_cutoff:
            continue
        _add(
            "fact_archive",
            source="memory_health:stale",
            preview="过时记忆（%s 未确认）：%s / %s" % (
                stamp.strftime("%Y-%m-%d"), item["subject"][:24], item["value"][:70]),
            evidence={
                "entry_id": item["entry_id"],
                "reason": "stale_since_%s" % stamp.strftime("%Y-%m-%d"),
            },
        )
    return proposals[:ordinary_start + max_items]


def scan_skills(skills: Iterable[Mapping[str, Any]], *,
                max_items: int = MAX_PROPOSALS) -> list[dict[str, Any]]:
    """规则联动：自学习技能也吃同一套「群娱乐噪声不记」规则。

    skills: [{id, display_name, description, prompts, tools, ...}]
    命中 → 一张 skill_archive 总票（审批通过后停用，不删盘）。
    """
    hits: list[str] = []
    for item in skills or ():
        skill_id = str(item.get("id") or "").strip()
        if not skill_id:
            continue
        parts = [skill_id, str(item.get("display_name") or ""),
                 str(item.get("description") or "")]
        parts.extend(str(x) for x in (item.get("prompts") or ()))
        parts.extend(str(x) for x in (item.get("tools") or ()))
        if _is_noise("\n".join(parts)):
            hits.append(skill_id)
    if not hits:
        return []
    return [{
        "type": "skill_archive",
        "source": "memory_health:rule_noise_skill",
        "preview": "规则清理：%d 个自学习技能含群娱乐内容（签到/抽卡等），建议停用"
                   % len(hits),
        "evidence": {"skill_ids": hits[:max_items * 10], "reason": "noise_rule",
                     "count": len(hits)},
    }]


def summary_line(proposals: list[dict[str, Any]], pending_before: int = 0,
                 pending_after: int = 0, scanned: int | None = None,
                 total: int | None = None) -> str:
    """汇总日志行。2026-12-28 借『巡检报告写分母』：查了多少/共多少，未扫部分不算通过。"""
    by_type: dict[str, int] = {}
    for item in proposals or ():
        by_type[str(item.get("type") or "")] = by_type.get(str(item.get("type") or ""), 0) + 1
    head = "记忆体检："
    if scanned is not None and total is not None:
        head += "扫描 %d/%d 条" % (int(scanned), int(total))
        skipped = max(0, int(total) - int(scanned))
        if skipped:
            head += "（未扫 %d 条，未扫部分不算通过）" % skipped
        head += "，"
    return (head + "新增提案 %d 条（%s），待审 %d→%d" % (
        len(proposals or ()),
        ("归档 %d / 取代 %d / 规则总票 %d" % (
            by_type.get("fact_archive", 0),
            by_type.get("fact_supersede", 0),
            by_type.get("rule_archive", 0) + by_type.get("skill_archive", 0))) if proposals else "无",
        int(pending_before), int(pending_after)))
