# -*- coding: utf-8 -*-
"""低频对话者的记忆不记（2026-12-24 主人定的硬规则）。

口径：近 N 天（默认 30）在本 bot 所有会话里发言不足 M 条（默认 10）的人算
「低频对话者」；主人、私聊白名单对象、自家 bot、官方机器人/系统号豁免。

命中时拦在三个地方：
- propose_memory_update 提案（main.py，给模型明确回执）
- 账本落库 apply_proposal（兜底，覆盖摘要压缩等自动写入）
- 人物档案 / 印象 / 记忆网人物节点（不建档案）

判定顺序：
1) 主体（subject）只点名低频者 → 拦；
2) 主体只点名非低频者（主人/常聊的人） → 放行，哪怕证据是低频者转述；
3) 主体没点名谁，或同时点到两类人 → 看证据消息的发送者，全是低频者才拦。

纯工具模块，任何异常都按「放行」处理，绝不打断记忆主链路。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

from .config import low_freq_options

OWN_BOT_IDS = frozenset({"2164057009", "1993593364"})
OFFICIAL_BOT_IDS = frozenset({"2854214469"})
_SYSTEM_NAMES = frozenset({"system", "astrbot", "unknown", "未知"})

_CACHE: dict[str, Any] = {"key": None, "at": 0.0, "snap": None}
_CACHE_TTL = 120.0


def _clean_name(value: Any) -> str:
    return str(value or "").strip()


def _exempt_ids(configured: Iterable[str]) -> set[str]:
    return (
        {str(x).strip() for x in (configured or ()) if str(x).strip()}
        | set(OWN_BOT_IDS)
        | set(OFFICIAL_BOT_IDS)
    )


async def snapshot(storage: Any) -> dict[str, Any]:
    """近 N 天发言统计 → 低频/非低频名单（120 秒缓存）。"""
    enabled, days, min_messages, configured_exempt = low_freq_options()
    exempt = _exempt_ids(configured_exempt)
    key = (id(storage), bool(enabled), int(days), int(min_messages), tuple(sorted(exempt)))
    now = time.monotonic()
    cached = _CACHE.get("snap")
    if _CACHE.get("key") == key and cached is not None and now - float(_CACHE.get("at") or 0) < _CACHE_TTL:
        return cached

    snap: dict[str, Any] = {
        "enabled": bool(enabled),
        "days": int(days),
        "min_messages": int(min_messages),
        "low": {},
        "high": {},
        "safe_low": {},
        "high_names": (),
        "exempt_ids": exempt,
    }
    if enabled:
        try:
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=int(days))
            ).isoformat(timespec="seconds")
            rows = await storage._fetchall(
                "SELECT mr.sender_id AS sid, MAX(mr.sender_name) AS name, "
                "SUM(CASE WHEN mr.occurred_at >= ? THEN 1 ELSE 0 END) AS recent "
                "FROM message_current mc "
                "JOIN message_identities mi ON mi.message_id=mc.message_id "
                "JOIN message_revisions mr ON mr.revision_id=mc.revision_id "
                "WHERE mc.is_deleted=0 GROUP BY mr.sender_id",
                (cutoff,),
            )
            recent: dict[str, int] = {}
            names: dict[str, str] = {}
            for row in rows or ():
                try:
                    sid = str(row["sid"] or "").strip()
                    name = _clean_name(row["name"])
                    count = int(row["recent"] or 0)
                except Exception:
                    continue
                if not sid:
                    continue
                recent[sid] = count
                names[sid] = name
            for sid, count in recent.items():
                name = names.get(sid, "")
                if sid in exempt or name.lower() in _SYSTEM_NAMES:
                    continue
                if count < int(min_messages):
                    snap["low"][sid] = name
                else:
                    snap["high"][sid] = name
            non_low_names = list(snap["high"].values()) + [
                names.get(sid, "") for sid in exempt
            ]
            snap["high_names"] = tuple(sorted({n for n in non_low_names if len(n) >= 2}))
            # 名字匹配很容易误伤（比如低频者也叫「晴空」，而主人叫「晴空与丝荧」）：
            # 名字是任何非低频者名字的子串、纯数字、没有字母数字的一律不做文本匹配。
            for sid, name in snap["low"].items():
                if len(name) < 2 or name.isdigit():
                    continue
                if not any(ch.isalnum() for ch in name):
                    continue
                if any(name in hn for hn in non_low_names if hn and hn != name):
                    continue
                snap["safe_low"][sid] = name
        except Exception:
            pass
    _CACHE.update({"key": key, "at": now, "snap": snap})
    return snap


async def _evidence_senders(storage: Any, message_ids: Sequence[Any]) -> list[tuple[str, str]]:
    ids = [str(x) for x in (message_ids or ()) if str(x)][:32]
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    rows = await storage._fetchall(
        "SELECT DISTINCT mr.sender_id AS sid, mr.sender_name AS name "
        "FROM message_current mc "
        "JOIN message_revisions mr ON mr.revision_id=mc.revision_id "
        f"WHERE mc.is_deleted=0 AND mc.message_id IN ({marks})",
        tuple(ids),
    )
    out: list[tuple[str, str]] = []
    for row in rows or ():
        try:
            sid = str(row["sid"] or "").strip()
            name = _clean_name(row["name"])
        except Exception:
            continue
        if sid:
            out.append((sid, name))
    return out


async def block_reason(
    storage: Any,
    *,
    subject: Any,
    value: Any = "",
    evidence_ids: Sequence[Any] = (),
) -> str:
    """该记忆是否命中「低频对话者不记」。命中返回原因（给日志/回执），不命中返回 ""。"""
    try:
        snap = await snapshot(storage)
    except Exception:
        return ""
    if not snap.get("enabled"):
        return ""
    low = snap.get("low") or {}
    if not low:
        return ""
    exempt = snap.get("exempt_ids") or set()
    high = snap.get("high") or {}
    text = str(subject or "")

    mentions_low = ""
    for sid, name in (snap.get("safe_low") or {}).items():
        if sid in text or name in text:
            mentions_low = name or sid
            break
    mentions_non_low = bool(text) and (
        any(sid in text for sid in high)
        or any(sid in text for sid in exempt)
        or any(name in text for name in (snap.get("high_names") or ()) if len(name) >= 2)
    )
    if mentions_low and not mentions_non_low:
        return "记忆对象是低频对话者（%s）" % mentions_low[:16]
    if mentions_non_low and not mentions_low:
        return ""

    try:
        senders = await _evidence_senders(storage, list(evidence_ids or ()))
    except Exception:
        senders = []
    human = [
        (sid, name) for sid, name in senders
        if sid not in exempt and name.lower() not in _SYSTEM_NAMES
    ]
    if human and all(sid in low for sid, _ in human):
        who = "、".join(sorted({
            (low.get(sid) or name or sid)[:16] for sid, name in human
        })[:3])
        return "证据来自低频对话者（%s）" % who
    return ""


async def low_freq_ids(storage: Any, user_ids: Iterable[Any]) -> set[str]:
    """这批用户里哪些是低频对话者（给人物档案/印象/记忆网人物节点用）。"""
    try:
        snap = await snapshot(storage)
    except Exception:
        return set()
    if not snap.get("enabled"):
        return set()
    low = snap.get("low") or {}
    return {str(x).strip() for x in (user_ids or ()) if str(x).strip() in low}


async def is_low_freq(storage: Any, user_id: Any) -> bool:
    return bool(await low_freq_ids(storage, [user_id]))
