# -*- coding: utf-8 -*-
"""睡眠收据（sleep receipt）：从记忆库的消息时间反推真实睡眠。

HANDOFF 2026-11-28「P0-④ 睡眠收据（模板日程→真状态）」的落地件，借 a-home-for-her
的睡眠账本思路：纯规则、零模型成本；**只读** ``message_revisions``，不写库、不进原文池、不上云。

口径（这三条别改，改了就是自报）：
- 夜间段 = 前一天 21:00 之后 + 当天 12:00 之前；段内最大消息间隔 ≥2h 视为睡着。
- 入睡/醒来都必须有**消息证据**；``planned_wake_at`` 不证明醒来（计划≠执行）。
- 睡眠债按 0.8 衰减累计 14 天；债高时目标时长从 7.5h 抬到 8.0/8.5h（最高 9h）。
- 醒来 30 分钟内是 recovering 相位，由 LifeState 把档位降成 quiet。

产出落 ``sleep_state.json``（默认 20 分钟最多重算一次），供 life_state 覆盖模板日程用。
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import timeutil

logger = logging.getLogger(__name__)

BASE_TARGET_H = 7.5        # 基础目标睡眠
MAX_TARGET_H = 9.0         # 目标上限（债再多也不让一天睡 9h 以上）
NIGHT_GAP_H = 2.0          # 超过这么久没消息 → 视为在睡
NIGHT_INTERRUPT_H = 0.3    # 夜间段里 0.3~2h 的间隔算一次中途醒
WAKE_GRACE_MIN = 30        # 醒来后的 recovering 窗口
HISTORY_DAYS = 14          # 睡眠债回看天数
CACHE_MINUTES = 20         # 重算最短间隔（云端库 1 万多条消息，别每 tick 查）


def _target_for(debt: float) -> float:
    """睡眠债越高，今晚目标越长（原文里 debt 影响 target 的那条）。"""
    target = BASE_TARGET_H + (0.5 if debt > 2 else 0.0) + (0.5 if debt > 4 else 0.0)
    return min(MAX_TARGET_H, target)


def _quality(slept: float, target: float, interruptions: int) -> str:
    if interruptions >= 5:
        return "碎"
    if slept < target - 1.5:
        return "短"
    return "整"


def _hhmm(moment: datetime) -> str:
    return moment.strftime("%H:%M")


def compute(
    db_path: Path | str,
    now: datetime | None = None,
    history_days: int = HISTORY_DAYS,
) -> dict[str, Any] | None:
    """从消息时间推一份睡眠收据；证据不足返回 None（调用方退回模板日程）。"""
    now = now or timeutil.now()
    path = Path(db_path)
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3.0)
        try:
            stamps = [
                row[0]
                for row in conn.execute(
                    "select occurred_at from message_revisions"
                    " where is_deleted=0 order by occurred_at"
                )
            ]
        finally:
            conn.close()
    except Exception as error:  # 库被锁/文件坏了都不许连累主流程
        logger.info("长程记忆：睡眠收据读库失败：%s", str(error)[:120])
        return None

    # 按本地日期归堆（timeutil 已定基准时区，云端 UTC 库也不会错日）
    by_day: dict[str, list[datetime]] = {}
    for raw in stamps:
        moment = timeutil.parse(raw)
        if moment is None:
            continue
        local = moment.astimezone(timeutil.zone())
        by_day.setdefault(local.strftime("%Y-%m-%d"), []).append(local)
    if not by_day:
        return None

    debt = 0.0
    rows: list[dict[str, Any]] = []
    for day in sorted(by_day)[-history_days:]:
        prev = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        night = [t for t in by_day.get(prev, []) if t.hour >= 21]
        night += [t for t in by_day.get(day, []) if t.hour < 12]
        night.sort()
        if len(night) < 2:
            continue
        gaps = [
            (night[i + 1] - night[i]).total_seconds() / 3600.0
            for i in range(len(night) - 1)
        ]
        if not gaps:
            continue
        biggest = max(gaps)
        if biggest < NIGHT_GAP_H:
            continue
        idx = gaps.index(biggest)
        slept = round(biggest, 1)
        target = _target_for(debt)  # 报出来的目标（债高就抬高）
        # 债只按基础目标累计——否则"目标越抬→债越涨"，会自激
        debt = round(debt * 0.8 + max(0.0, BASE_TARGET_H - slept), 2)
        rows.append(
            {
                "day": day,
                "sleep_at": _hhmm(night[idx]),
                "wake_at": _hhmm(night[idx + 1]),
                "slept_h": slept,
                "interruptions": sum(
                    1 for g in gaps if NIGHT_INTERRUPT_H <= g < NIGHT_GAP_H
                ),
                "target_h": target,
                "debt_h": debt,
            }
        )
    if not rows:
        return None

    last = rows[-1]
    target = float(last["target_h"])
    woke = datetime.strptime(f"{last['day']} {last['wake_at']}", "%Y-%m-%d %H:%M")
    woke = woke.replace(tzinfo=timeutil.zone())
    today = now.strftime("%Y-%m-%d")
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    receipt = {
        "computed_at": now.isoformat(timespec="seconds"),
        "day": last["day"],
        "sleep_at": last["sleep_at"],
        "wake_at": last["wake_at"],
        "wake_at_dt": woke.isoformat(),
        "slept_h": last["slept_h"],
        "target_h": target,
        "debt_h": float(last["debt_h"]),
        "interruptions": int(last["interruptions"]),
        "quality": _quality(
            float(last["slept_h"]), target, int(last["interruptions"])
        ),
        "oversleep": bool(float(last["slept_h"]) >= target + 1.5),
        "days": len(rows),
        "evidence": "message_gap",
        "fresh": last["day"] in (today, yesterday),
        "history": [
            {
                "day": r["day"],
                "sleep_at": r["sleep_at"],
                "wake_at": r["wake_at"],
                "slept_h": r["slept_h"],
            }
            for r in rows[-3:]
        ],
    }
    return receipt


def with_phase(receipt: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """把与"现在"有关的相位（recovering / wake_until）补上；其余字段保持缓存原样。"""
    if not receipt:
        return None
    now = now or timeutil.now()
    out = dict(receipt)
    try:
        woke = datetime.fromisoformat(str(out.get("wake_at_dt") or ""))
    except ValueError:
        return out
    minutes = (now - woke).total_seconds() / 60.0
    same_day = str(out.get("day")) == now.strftime("%Y-%m-%d")
    out["recovering"] = bool(same_day and 0 <= minutes <= WAKE_GRACE_MIN)
    out["recovering_minutes"] = int(minutes) if out["recovering"] else 0
    wake_until = woke + timedelta(minutes=WAKE_GRACE_MIN)
    out["wake_until"] = _hhmm(wake_until)
    return out


class SleepReceipts:
    """带缓存的睡眠收据：库路径默认取 life_state.json 旁边的 memory.db。"""

    def __init__(
        self,
        root: Path | str,
        db_path: Path | str | None = None,
        cache_minutes: int = CACHE_MINUTES,
    ) -> None:
        self.root = Path(root)
        self.db_path = Path(db_path) if db_path else self.root / "memory.db"
        self.cache_path = self.root / "sleep_state.json"
        self.cache_minutes = cache_minutes
        self._data: dict[str, Any] | None = None

    # ---------- 缓存 ----------
    def _read_cache(self) -> dict[str, Any] | None:
        try:
            if self.cache_path.exists():
                return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None

    def _write_cache(self, data: dict[str, Any]) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            tmp.replace(self.cache_path)
        except Exception:
            pass

    def _fresh(self, data: dict[str, Any], now: datetime) -> bool:
        try:
            stamp = datetime.fromisoformat(str(data.get("computed_at")))
        except ValueError:
            return False
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timeutil.zone())
        if stamp.astimezone(timeutil.zone()).strftime("%Y-%m-%d") != now.strftime("%Y-%m-%d"):
            return False  # 跨日必须重算，否则"昨夜"会停在昨天
        delta = (now - stamp).total_seconds()
        return 0 <= delta < self.cache_minutes * 60  # 负值=时钟回拨，重算更安全

    # ---------- 对外 ----------
    def get(self, now: datetime | None = None) -> dict[str, Any] | None:
        now = now or timeutil.now()
        data = self._data if self._data is not None else self._read_cache()
        if data is None or not self._fresh(data, now):
            data = compute(self.db_path, now)
            if data is not None:
                self._write_cache(data)
        self._data = data
        return with_phase(data, now)

    def invalidate(self) -> None:
        self._data = None
