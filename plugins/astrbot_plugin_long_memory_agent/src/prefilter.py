"""前置过滤（2026-12-26 借鲸梦第②招剩余）：按关系线 + 时间给检索候选重排。

- 时间线：问句有「以前/之前/上次/当时…」= past，不按新旧压；
  有「最近/现在/今天/刚才…」= now，近几天权重大；都没有 = neutral，
  轻微偏向新消息（30 天半衰）。解析不了的时间一律当不惩罚。
- 关系线：当前说话人（speaker_id/name）说的话、cue 里出现的人名，权重更高；
  第一人称问句（我/自己/咱）更偏向说话人自己的话，别人说的降权。
- 纯函数、不抛；off/log/on 三态，默认 log（只打日志，不改顺序/分数）。
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

PAST_CUES = ("以前", "之前", "上次", "那次", "当时", "记得", "小时候", "曾经",
             "过去", "最初", "那时", "当年", "回忆", "那时候", "上次说")
NOW_CUES = ("最近", "现在", "今天", "昨天", "刚才", "刚刚", "这几天", "这两天",
            "目前", "正在", "眼下", "这会儿", "如今", "这几天里")
FIRST_PERSON_CUES = ("我", "自己", "本人", "咱")


def time_intent(cue: Any) -> str:
    """问句的时间意图：past / now / neutral（有 past 词优先，避免「以前」被当现在）。"""
    text = str(cue or "")
    if not text:
        return "neutral"
    if any(word in text for word in PAST_CUES):
        return "past"
    if any(word in text for word in NOW_CUES):
        return "now"
    return "neutral"


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def recency_weight(occurred_at: Any, now: Any, intent: str = "neutral") -> float:
    """时间权重：past 恒为 1.0；now 强衰减；neutral 弱衰减。解析失败不惩罚。"""
    if intent == "past":
        return 1.0
    then = _parse_time(occurred_at)
    current = _parse_time(now) if now is not None else datetime.now(timezone.utc)
    if then is None or current is None:
        return 1.0
    days = max(0.0, (current - then).total_seconds() / 86400.0)
    if intent == "now":
        half_life, floor = 7.0, 0.15
    else:
        half_life, floor = 30.0, 0.35
    return floor + (1.0 - floor) * math.exp(-days / half_life)


def relation_boost(hit: Any, cue: Any, speaker_id: Any = "",
                   speaker_name: Any = "") -> float:
    """关系线权重：当前说话人自己的话 > 提到 TA 的 > 别人的话（第一人称问句才明显降别人）。"""
    boost = 1.0
    text = str(cue or "")
    personal = any(word in text for word in FIRST_PERSON_CUES)
    hit_sender = str(getattr(hit, "sender_id", "") or "")
    speaker = str(speaker_id or "")
    if speaker and hit_sender == speaker:
        boost += 0.25 if personal else 0.10
    elif speaker and personal:
        boost -= 0.15
    name = str(speaker_name or "")
    snippet = str(getattr(hit, "snippet", "") or "")
    if name and name in snippet:
        boost += 0.15
    return max(0.5, boost)


def rerank(hits: Any, cue: Any, *, speaker_id: Any = "", speaker_name: Any = "",
           now: Any = None, mode: str = "log") -> tuple[list[Any], dict[str, Any]]:
    """按时间/关系重排候选；off 原样返回，log 只算不改，on 改序并更新 score。"""
    items = list(hits or [])
    info: dict[str, Any] = {
        "mode": str(mode or "off"), "intent": time_intent(cue), "total": len(items),
        "changed": 0, "old_top": items[0].message_id if items else "",
        "new_top": items[0].message_id if items else "",
    }
    if not items or str(mode or "off") not in ("log", "on"):
        return items, info
    intent = info["intent"]
    scored: list[tuple[float, int, Any]] = []
    for index, hit in enumerate(items):
        base = float(getattr(hit, "score", 0.0) or 0.0)
        weight = recency_weight(getattr(hit, "occurred_at", ""), now, intent)
        weight *= relation_boost(hit, cue, speaker_id, speaker_name)
        scored.append((base * weight, index, hit))
    ordered = sorted(scored, key=lambda item: (-item[0], item[1]))
    info["changed"] = sum(1 for pos, (_, index, _) in enumerate(ordered) if index != pos)
    info["new_top"] = ordered[0][2].message_id if ordered else ""
    if str(mode) != "on":
        return items, info
    out: list[Any] = []
    for score, _, hit in ordered:
        hit.score = score
        out.append(hit)
    return out, info
