# -*- coding: utf-8 -*-
"""记忆墓碑（2026-11-30，借 astrbot_plugin_autonomous_companion 的「墓碑」思路，只借机制）。

注：2026-11-30 核对 dsh-memory-tide 源码后确认，**它的仓库里没有墓碑卡实现**
（它的「记忆潮汐」是热/冷目录阶梯 + 超限删除），所以这里的卡片字段不是从它抄来的；
只保留「淡出留痕」这一个思路，字段按我们自己的 decay 公式算。

我们不删记忆（衰减只让它们淡出注入），所以说不上「被收走」；但**淡出本身值得留痕**：
一条记忆从「还常被想起」变成「没人再提」，这个转折只写在强度数字里，人看不见。

墓碑卡就是把这一刻记下来：多久没被提到、原本是什么时候进来的、被想起过几次、
最后那段话是什么。写进 `<插件数据目录>/墓碑/墓碑-YYYY-MM.md` + `.jsonl`，
同一 entry_id 只写一次（`.carded_ids.json` 去重）。

只读 DB，不改任何记忆；没删任何东西。
"""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import decay, timeutil


def _parse(value: Any) -> dt.datetime | None:
    return timeutil.parse(value)


def _days_between(then: Any, now: dt.datetime) -> float | None:
    moment = _parse(then)
    if moment is None:
        return None
    return round(max(0.0, (now - moment).total_seconds() / 86400.0), 1)


def _remain_days(importance: float, strength_now: float, recalls: int,
                 reinforce: int, kind: str) -> float | None:
    """按 decay.strength 的反函数算「照现在这样没人提，还能活几天」。

    借 dsh-memory-tide 墓碑卡第 2 个字段（原本还能活多久）。
    base = imp^0.8 * exp(-k*h/imp)，bonus 是固定加项；解 base 从「现在」降到 FAINT 的小时数。
    """
    try:
        imp = max(0.05, min(1.0, float(importance)))
    except (TypeError, ValueError):
        imp = 0.5
    bonus = min(0.4, 0.08 * (max(0, int(recalls or 0)) + 0.5 * max(0, int(reinforce or 0))))
    base_now = float(strength_now) - bonus
    if base_now <= decay.FAINT:
        return 0.0
    days = decay.HALFLIFE_DAYS.get(str(kind or "").strip().lower(), decay.DEFAULT_HALFLIFE_DAYS)
    k = math.log(2.0) / (2.0 * max(0.5, float(days)) * 24.0)
    hours = (imp / k) * math.log(base_now / decay.FAINT)
    return round(max(0.0, hours / 24.0), 1)


def cards_from_rows(rows: Iterable[Mapping[str, Any]], *,
                    now: dt.datetime | None = None,
                    limit: int = 20) -> list[dict[str, Any]]:
    """从 catalog 行算墓碑卡（纯函数，方便离线测试）。"""
    moment_now = now or timeutil.now()
    cards: list[dict[str, Any]] = []
    for row in rows:
        try:
            strength = decay.strength(
                float(row.get("importance") or 0.5),
                str(row.get("updated_at") or ""),
                int(row.get("recall_count") or 0),
                int(row.get("reinforce_count") or 0),
                now=moment_now,
                kind=str(row.get("kind") or ""),
            )
        except Exception:
            continue
        if strength >= decay.FAINT:
            continue
        last_touch = str(row.get("last_recall_at") or row.get("updated_at") or "")
        remain = _remain_days(
            float(row.get("importance") or 0.5), strength,
            int(row.get("recall_count") or 0), int(row.get("reinforce_count") or 0),
            str(row.get("kind") or ""))
        cards.append({
            "entry_id": str(row.get("entry_id") or ""),
            "scope_id": str(row.get("scope_id") or ""),
            "scope_name": str(row.get("scope_name") or ""),
            "kind": str(row.get("kind") or ""),
            "subject": str(row.get("subject") or ""),
            "value": str(row.get("value") or ""),
            "strength": round(float(strength), 3),
            "importance": round(float(row.get("importance") or 0.5), 3),
            "recalls": int(row.get("recall_count") or 0) + int(row.get("reinforce_count") or 0),
            "last_touch": last_touch,
            "idle_days": _days_between(last_touch, moment_now),
            "age_days": _days_between(row.get("created_at"), moment_now),
            "remain_days": remain,
            "last_words": str(row.get("last_words") or "")[:120],
            "forgot_at": moment_now.isoformat(timespec="seconds"),
        })
    cards.sort(key=lambda item: (item["strength"], -(item["idle_days"] or 0.0)))
    return cards[:max(1, int(limit or 20))]


async def faded_entries(storage: Any, *, limit: int = 20,
                        scan: int = 400) -> list[dict[str, Any]]:
    """扫一遍 catalog，挑出已经淡到遗忘库（强度 < FAINT）的条目。"""
    db = storage._conn()
    cursor = await db.execute(
        "SELECT c.entry_id,c.memory_id,c.scope_id,c.kind,c.subject,c.value,c.importance,"
        "c.updated_at,c.last_recall_at,c.recall_count,c.reinforce_count,"
        "m.created_at,COALESCE(s.display_name,'') AS scope_name "
        "FROM catalog_entries c "
        "JOIN memory_items m ON m.memory_id=c.memory_id "
        "LEFT JOIN scopes s ON s.scope_id=c.scope_id "
        "WHERE c.status='active' ORDER BY c.updated_at DESC LIMIT ?",
        (max(1, min(int(scan or 400), 2000)),))
    rows = [dict(row) for row in await cursor.fetchall()]
    await _attach_last_words(db, rows)
    return cards_from_rows(rows, limit=limit)


async def _attach_last_words(db: Any, rows: list[dict[str, Any]], *, keep: int = 0) -> None:
    """给墓碑行补「最后提到它的那句话」——只读，取每条记忆证据里最新的一条原文。

    借 dsh-memory-tide 墓碑卡第 4 个字段。keep=0 表示全部补；可以只补前 keep 条省查询。
    """
    targets = rows[:keep] if keep else rows
    ids = [str(r.get("memory_id") or "") for r in targets if r.get("memory_id")]
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    try:
        cursor = await db.execute(
            "SELECT me.memory_id,mr.text,mr.occurred_at FROM memory_evidence me "
            "JOIN message_revisions mr ON mr.message_id=me.message_id "
            f"WHERE me.memory_id IN ({marks}) "
            "ORDER BY mr.occurred_at DESC", (*ids,))
        seen: dict[str, str] = {}
        for row in await cursor.fetchall():
            key = str(row[0])
            if key in seen:
                continue
            text = " ".join(str(row[1] or "").split())
            if text:
                seen[key] = text[:120]
            if len(seen) >= len(ids):
                break
    except Exception:
        return
    for row in targets:
        text = seen.get(str(row.get("memory_id") or ""))
        if text:
            row["last_words"] = text


def _load_carded(base: Path) -> set[str]:
    try:
        data = json.loads((base / ".carded_ids.json").read_text(encoding="utf-8"))
        return set(str(x) for x in (data or []))
    except (OSError, ValueError):
        return set()


def render_card(card: Mapping[str, Any]) -> str:
    lines = ["### %s" % (card.get("subject") or card.get("entry_id")),
             "- 内容：%s" % (str(card.get("value") or "")[:300]),
             "- 类型：%s｜会话：%s" % (card.get("kind"), card.get("scope_name") or card.get("scope_id")),
             "- 强度：%.3f（低于 %.2f = 不再进注入）" % (
                 float(card.get("strength") or 0), decay.FAINT)]
    if card.get("idle_days") is not None:
        lines.append("- 已经 %s 天没人提到它" % card.get("idle_days"))
    if card.get("age_days") is not None:
        lines.append("- 在柜里待了 %s 天" % card.get("age_days"))
    if card.get("remain_days") is not None:
        lines.append("- 照现在没人提，还能活 %s 天" % card.get("remain_days"))
    lines.append("- 被想起过 %s 次" % card.get("recalls"))
    if card.get("last_words"):
        lines.append("- 最后提到它的那句话：%s" % card.get("last_words"))
    subject = str(card.get("subject") or "").strip()
    if subject:
        lines.append("- 想找回来：在记忆面板搜「%s」（entry_id %s）"
                     % (subject, str(card.get("entry_id") or "")[:12]))
    return "\n".join(lines) + "\n"


def write_cards(root: str | Path, cards: Iterable[Mapping[str, Any]],
                dry_run: bool = False) -> dict[str, Any]:
    """把墓碑卡落盘（同 entry_id 只写一次）。返回写了哪些、路径。

    dry_run=True 时只算「会写哪几张」，不落盘（借 dsh-memory-tide 的演练模式思路）。
    """
    base = Path(root) / "墓碑"
    fresh: list[dict[str, Any]] = []
    seen = _load_carded(base)
    for card in cards:
        entry_id = str(card.get("entry_id") or "")
        if entry_id and entry_id not in seen:
            fresh.append(dict(card))
            seen.add(entry_id)
    if not fresh:
        return {"written": 0, "path": ""}
    if dry_run:
        return {"written": 0, "path": "", "dry_run": True,
                "would_write": len(fresh),
                "entry_ids": [str(c.get("entry_id") or "") for c in fresh]}
    try:
        base.mkdir(parents=True, exist_ok=True)
        month = dt.datetime.now().strftime("%Y-%m")
        md_path = base / ("墓碑-%s.md" % month)
        jsonl_path = base / ("墓碑-%s.jsonl" % month)
        heading = "" if md_path.exists() else "# 墓碑 · %s\n\n> 淡出注入的记忆；只留卡，不删任何东西。\n\n" % month
        with md_path.open("a", encoding="utf-8") as fh:
            if heading:
                fh.write(heading)
            for card in fresh:
                fh.write(render_card(card) + "\n")
        with jsonl_path.open("a", encoding="utf-8") as fh:
            for card in fresh:
                fh.write(json.dumps(card, ensure_ascii=False) + "\n")
        (base / ".carded_ids.json").write_text(
            json.dumps(sorted(seen), ensure_ascii=False), encoding="utf-8")
        return {"written": len(fresh), "path": str(md_path)}
    except OSError as error:
        return {"written": 0, "path": "", "error": str(error)[:160]}
