# -*- coding: utf-8 -*-
"""P1 单槽候选管线（机会层）——只负责「这一轮该不该开口、为什么开口」。

边界（重要）：
- 只做候选的收集、过滤、排序、确定性抽样、发前复核；**不生成内容**，内容仍由现有
  action loop 出（省钱：这一层零模型成本）。
- 不读写记忆库、不联网，只落一个小状态文件（各用途冷却 + 当日投递计数 + 回执）。
- 已开启（11-28 09:35 主人点头）：`ENABLED=True`，观察 3 天；回滚改回 False 后重启。

来源优先级（越小越优先）：日程约定 > 生活/活动 > 醒来 > 问候 > 饭点 > 关系 > 旧话题追进 > 纯自发。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

ENABLED = True

DEFAULT_TZ = dt.timezone(dt.timedelta(hours=8))
DEFAULT_WINDOW_SECONDS = 15 * 60
DEFAULT_PURPOSE_GAP = 45 * 60  # 同一用途两次开口至少隔 45 分钟

SOURCE_PRIORITY: dict[str, int] = {
    "agenda": 0,
    "activity": 1,
    "wake": 2,
    "greeting": 3,
    "meal": 4,
    "relation": 5,
    "followup": 6,
    "free": 7,
}

# 用途 -> 两次开口的最小间隔（秒）；没写的走 DEFAULT_PURPOSE_GAP
PURPOSE_GAP: dict[str, int] = {
    "greet_morning": 6 * 3600,
    "greet_noon": 6 * 3600,
    "greet_night": 6 * 3600,
    "meal": 2 * 3600,
    "free": 3 * 3600,
}


def _now_ts(now: Any = None) -> float:
    if now is None:
        return dt.datetime.now(DEFAULT_TZ).timestamp()
    if isinstance(now, (int, float)):
        return float(now)
    if isinstance(now, dt.datetime):
        return (now if now.tzinfo else now.replace(tzinfo=DEFAULT_TZ)).timestamp()
    return dt.datetime.now(DEFAULT_TZ).timestamp()


def _day_key(now: Any = None) -> str:
    ts = _now_ts(now)
    return dt.datetime.fromtimestamp(ts, DEFAULT_TZ).strftime("%Y-%m-%d")


def _roll(*parts: Any) -> float:
    """确定性骰子：同样的 (作用域+机会+用途+日期) 永远同一个数，不每 tick 重掷。"""
    raw = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return int(digest, 16) / float(0xFFFFFFFFFFFF)


@dataclass
class Opportunity:
    """一个「可以开口」的机会：谁给的、为了什么、什么时候过期。"""
    id: str
    source: str
    kind: str = "private_chat"
    purpose: str = ""
    detail: str = ""
    weight: float = 0.45          # 抽样概率（0~1）
    created_at: float = 0.0
    expires_at: float = 0.0
    token: str = ""               # 发前复核用：来源证据指纹
    evidence: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def priority(self) -> int:
        return SOURCE_PRIORITY.get(self.source, 9)

    def expired(self, now: Any = None) -> bool:
        return bool(self.expires_at) and _now_ts(now) >= float(self.expires_at)

    def as_dict(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data.pop("raw", None)
        return data


class ProactivePipeline:
    """单槽：一个 tick 最多选一个机会。状态落一个小 json。"""

    def __init__(self, path: str | Path | None = None, tz: dt.tzinfo | None = None) -> None:
        self.path = Path(path) if path is not None else (
            Path(__file__).resolve().parent.parent / "proactive_pipeline.json")
        self.tz = tz or DEFAULT_TZ
        self._lock = threading.RLock()
        self._state: dict[str, Any] = self._load()

    # ---------------------------------------------------------------- 状态
    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("purposes", {})
                data.setdefault("sent", {})
                data.setdefault("receipts", {})
                return data
        except (OSError, ValueError):
            pass
        return {"purposes": {}, "sent": {}, "receipts": {}}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _last_sent(self, purpose: str) -> float:
        return float((self._state["purposes"].get(purpose) or 0) or 0)

    # ---------------------------------------------------------------- 选
    def choose(self, opportunities: Iterable[Opportunity], now: Any = None,
               *, scope: str = "", sample: bool = True) -> tuple[Opportunity | None, list[tuple[Opportunity, str]]]:
        """单槽选择：过滤 → 按 (来源优先级, -权重, -创建时间) 排序 → 确定性抽样 → 取第一个。

        返回 (选中的机会或 None, [(被拒机会, reason)] )。
        """
        ts = _now_ts(now)
        day = _day_key(now)
        rejects: list[tuple[Opportunity, str]] = []
        alive: list[Opportunity] = []
        for opp in opportunities or ():
            if not isinstance(opp, Opportunity):
                continue
            if opp.expired(ts):
                rejects.append((opp, "expired"))
                continue
            purpose = opp.purpose or opp.source
            gap = PURPOSE_GAP.get(purpose, DEFAULT_PURPOSE_GAP)
            last = self._last_sent(purpose)
            if last and ts - last < gap:
                rejects.append((opp, "cooldown"))
                continue
            alive.append(opp)
        if not alive:
            return None, rejects
        alive.sort(key=lambda o: (o.priority(), -float(o.weight), -(o.created_at or 0.0)))
        chosen: Opportunity | None = None
        for opp in alive:
            if sample:
                purpose = opp.purpose or opp.source
                value = _roll(scope, opp.id, purpose, day)
                if value > max(0.0, min(1.0, float(opp.weight))):
                    rejects.append((opp, "sample"))
                    continue
            chosen = opp
            # 没选中的也记成"被别人抢占"，方便看单槽是否在起作用
            break
        if chosen is not None:
            for opp in alive:
                if opp is chosen:
                    continue
                rejects.append((opp, "preempted"))
        return chosen, rejects

    # ---------------------------------------------------------------- 记
    def note_sent(self, opp: Opportunity, now: Any = None, receipt: str = "delivered") -> None:
        with self._lock:
            ts = _now_ts(now)
            purpose = opp.purpose or opp.source
            self._state["purposes"][purpose] = ts
            day = _day_key(now)
            self._state["sent"][day] = int(self._state["sent"].get(day) or 0) + 1
            self._state["receipts"][opp.id] = receipt
            # 只留最近 200 天，防文件长胖
            for key in sorted(self._state["sent"])[:-200]:
                self._state["sent"].pop(key, None)
            self._save()

    def stats(self, now: Any = None) -> dict[str, Any]:
        day = _day_key(now)
        return {
            "sent_today": int(self._state["sent"].get(day) or 0),
            "purposes": len(self._state["purposes"]),
            "receipts": len(self._state["receipts"]),
        }


# -------------------------------------------------------------------- 生产器
def from_life_events(events: Iterable[Mapping[str, Any]], now: Any = None,
                     window_seconds: int = DEFAULT_WINDOW_SECONDS) -> list[Opportunity]:
    """生活档位事件 -> 候选。只把「进入有空档位」变成机会，不判断发不发。"""
    ts = _now_ts(now)
    day = _day_key(now)
    out: list[Opportunity] = []
    for event in events or ():
        slot = (event or {}).get("slot") or {}
        if str(slot.get("availability")) != "free":
            continue
        start = slot.get("start")
        opp_id = "schedule:%s:%s" % (day, start)
        out.append(Opportunity(
            id=opp_id, source="activity", purpose="schedule",
            detail=str(slot.get("activity") or ""),
            weight=0.80, created_at=ts, expires_at=ts + window_seconds,
            token="%s|%s|%s" % (day, start, slot.get("activity")),
            evidence={"slot": dict(slot)}, raw=dict(event or {}),
        ))
    return out


def greeting_label(now: Any = None) -> str:
    """当前落在哪个问候窗口（没有就空串）。"""
    ts = _now_ts(now)
    hour = dt.datetime.fromtimestamp(ts, DEFAULT_TZ).hour
    minute = dt.datetime.fromtimestamp(ts, DEFAULT_TZ).minute
    clock = hour + minute / 60.0
    if 6.5 <= clock < 9.5:
        return "greet_morning"
    if 11.5 <= clock < 13.5:
        return "greet_noon"
    if 21.0 <= clock < 23.5:
        return "greet_night"
    return ""


def from_greeting_windows(now: Any = None) -> list[Opportunity]:
    """问候窗口 -> 候选（频率靠 purpose 冷却挡，不在这里判断）。"""
    ts = _now_ts(now)
    label = greeting_label(now)
    if not label:
        return []
    day = _day_key(now)
    return [Opportunity(
        id="%s:%s" % (label, day), source="greeting", purpose=label,
        detail=label, weight=0.35, created_at=ts, expires_at=ts + 45 * 60,
        token="%s|%s" % (day, label), evidence={"window": label},
    )]


def latest_source_token(opp: Opportunity) -> str:
    """发前复核用的指纹（调用方传当前来源算出来的 token 比对）。"""
    return str(opp.token or "")
