"""生活日程状态机（life state machine）。

2026-11-28 借自 menglimi/astrbot_plugin_private_companion 的「生活日程/状态机」机制，
按「纯规则、零模型调用」重写：用一张按工作日/周末的模板排出一整天的活动档位
（activity / location / availability），持久化到 life_state.json，心跳每次 tick
做一次状态迁移，得到「现在在做什么、还能不能被打扰、下一档是什么」。

availability 语义：
- free  有空（可以主动找人说话）
- quiet 不便打扰（尽量不要主动，回话正常）
- busy  在忙（上课/写作业，别主动凑）
- sleep 睡觉（禁止主动）
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

try:  # 睡眠收据是加分件：缺了/坏了退回模板日程，不许连累状态机
    from .sleep_receipt import SleepReceipts, WAKE_GRACE_MIN
except Exception:  # pragma: no cover
    SleepReceipts = None  # type: ignore[assignment]
    WAKE_GRACE_MIN = 30

logger = logging.getLogger(__name__)

AVAILABILITY_LABELS = {
    "free": "有空",
    "quiet": "不便打扰",
    "busy": "在忙",
    "sleep": "睡觉",
}

# (起始分钟, 活动, 地点, availability, 备注)
_WEEKDAY_TEMPLATE: tuple[tuple[int, str, str, str, str], ...] = (
    (0, "睡觉", "床上", "sleep", "睡熟了"),
    (390, "刚醒", "床上", "quiet", "赖床刷手机"),      # 06:30
    (430, "吃早饭", "家里", "free", "边吃边看手机"),   # 07:10
    (465, "去学校", "路上", "free", "通勤"),          # 07:45
    (490, "上课", "教室", "busy", "上午的课"),        # 08:10
    (700, "吃午饭", "食堂", "free", "午饭"),          # 11:40
    (745, "午休", "宿舍", "quiet", "眯一会儿"),        # 12:25
    (815, "上课", "教室", "busy", "下午的课"),        # 13:35
    (1020, "放学", "路上", "free", "回家路上"),        # 17:00
    (1080, "吃晚饭", "家里", "free", "晚饭"),          # 18:00
    (1140, "写作业", "书桌", "busy", "作业时间"),      # 19:00
    (1290, "自由时间", "家里", "free", "放松"),        # 21:30
    (1380, "准备睡觉", "床上", "quiet", "洗漱躺下"),   # 23:00
)

_WEEKEND_TEMPLATE: tuple[tuple[int, str, str, str, str], ...] = (
    (0, "睡觉", "床上", "sleep", "睡懒觉"),
    (540, "刚醒", "床上", "quiet", "赖床"),            # 09:00
    (600, "吃早饭", "家里", "free", "慢慢吃"),         # 10:00
    (960, "自由时间", "家里", "free", "窝着刷手机"),   # 16:00
    (1080, "吃晚饭", "家里", "free", "晚饭"),          # 18:00
    (1260, "自由时间", "家里", "free", "玩手机"),      # 21:00
    (1380, "准备睡觉", "床上", "quiet", "洗漱躺下"),   # 23:00
)


@dataclass(slots=True)
class LifeSlot:
    start: int
    activity: str
    location: str
    availability: str
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "activity": self.activity,
            "location": self.location,
            "availability": self.availability,
            "note": self.note,
            "time": f"{self.start // 60:02d}:{self.start % 60:02d}",
        }


class LifeState:
    """按天生成、跨天自动重建的日程状态机（不调模型）。"""

    def __init__(self, path: Path | str, db_path: Path | str | None = None) -> None:
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        self._load()
        # 睡眠收据：默认读 life_state.json 旁边的 memory.db（两端目录结构一致）
        self.sleep: Any = None
        if SleepReceipts is not None:
            try:
                self.sleep = SleepReceipts(self.path.parent, db_path)
                receipt = self.sleep.get()
                if receipt:
                    logger.info("长程记忆：睡眠收据——%s", self._receipt_line(receipt))
                else:
                    logger.info("长程记忆：睡眠收据——消息证据不足，仍用模板日程")
            except Exception as error:
                logger.warning("长程记忆：睡眠收据初始化失败：%s", str(error)[:150])
                self.sleep = None

    # ---------- 睡眠收据 ----------
    def _receipt(self, now: datetime | None = None) -> dict[str, Any] | None:
        if self.sleep is None:
            return None
        try:
            return self.sleep.get(now or datetime.now())
        except Exception:
            return None

    @staticmethod
    def _receipt_line(receipt: dict[str, Any], now: datetime | None = None) -> str:
        """一行给人看/进日志的睡眠摘要（不给模型时就只有日志用）。"""
        now = now or datetime.now()
        if receipt.get("recovering"):
            return (
                f"刚起来 {receipt.get('recovering_minutes', 0)} 分钟"
                f"（{receipt.get('wake_at')} 醒），还在回神"
            )
        head = (
            f"{receipt.get('day')} 早 {receipt.get('wake_at')} 起，前一晚 "
            f"{receipt.get('sleep_at')} 停话，睡 {receipt.get('slept_h')}h"
            f"（{receipt.get('quality')}，中断 {receipt.get('interruptions')} 次，"
            f"睡债 {float(receipt.get('debt_h') or 0):+.1f}h，目标 {receipt.get('target_h')}h）"
        )
        if not receipt.get("fresh"):
            head += "；这份记录已过期（今天还没消息证据）"
        return head

    def _tune_by_debt(self, slots: list[dict[str, Any]], debt: float) -> None:
        """睡债高就把「准备睡觉」提前（最多 1 小时）；模板仍是模板，只调这一档。"""
        if debt < 2:
            return
        extra = min(60, int(debt) * 15)
        for slot in slots:
            if slot.get("activity") != "准备睡觉":
                continue
            start = max(1200, int(slot.get("start", 1380)) - extra)
            slot["start"] = start
            slot["time"] = f"{start // 60:02d}:{start % 60:02d}"
            slot["note"] = f"{slot.get('note') or ''}（睡债 {debt:.1f}h，早点躺）"
            return

    # ---------- 持久化 ----------
    def _load(self) -> None:
        try:
            if self.path.exists():
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self._data = {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except Exception:
            pass

    # ---------- 模板 ----------
    @staticmethod
    def _template(now: datetime) -> Iterable[tuple[int, str, str, str, str]]:
        return _WEEKEND_TEMPLATE if now.weekday() >= 5 else _WEEKDAY_TEMPLATE

    def _day(self, now: datetime) -> dict[str, Any]:
        key = now.strftime("%Y-%m-%d")
        if self._data.get("date") != key:
            slots = [
                LifeSlot(start, activity, location, availability, note).as_dict()
                for start, activity, location, availability, note in self._template(now)
            ]
            receipt = self._receipt(now)
            debt = float(receipt.get("debt_h") or 0) if receipt else 0.0
            self._tune_by_debt(slots, debt)
            self._data = {
                "date": key,
                "weekend": now.weekday() >= 5,
                "slots": slots,
                "last_start": None,
                "last_avail": None,
                "updated_at": now.isoformat(timespec="minutes"),
            }
            self._save()
        return self._data

    # ---------- 状态机 ----------
    def slots(self, now: datetime | None = None) -> list[dict[str, Any]]:
        return list(self._day(now or datetime.now()).get("slots") or [])

    def slot_at(self, now: datetime) -> tuple[dict[str, Any], int]:
        slots = self.slots(now)
        minute = now.hour * 60 + now.minute
        index = 0
        for i, slot in enumerate(slots):
            if int(slot.get("start", 0)) <= minute:
                index = i
            else:
                break
        return self._overlay(now, slots[index]), index

    def _overlay(self, now: datetime, slot: dict[str, Any]) -> dict[str, Any]:
        """用真实睡眠收据覆盖模板：还没起→睡觉，刚醒 30 分钟→quiet（计划≠执行）。"""
        receipt = self._receipt(now)
        if not receipt:
            return slot
        patch: dict[str, Any] = {}
        try:
            woke = datetime.fromisoformat(str(receipt.get("wake_at_dt") or ""))
        except ValueError:
            return slot
        if receipt.get("fresh") and str(receipt.get("day")) == now.strftime("%Y-%m-%d"):
            minutes = (now - woke).total_seconds() / 60.0
            if minutes < 0:
                patch = {
                    "activity": "睡觉",
                    "location": "床上",
                    "availability": "sleep",
                    "note": f"真睡着（{receipt.get('wake_at')} 才起）",
                }
            elif minutes <= WAKE_GRACE_MIN:
                patch = {
                    "activity": "刚醒",
                    "availability": "quiet",
                    "note": f"真起来 {receipt.get('wake_at')}，还在回神",
                }
        return {**slot, **patch} if patch else slot

    def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """心跳调用：日常维护 + 返回本次的状态迁移事件（进入新档位）。"""
        now = now or datetime.now()
        day = self._day(now)
        slot, index = self.slot_at(now)
        events: list[dict[str, Any]] = []
        previous = day.get("last_start")
        previous_avail = day.get("last_avail")
        current_avail = str(slot.get("availability") or "")
        # 2026-11-28：睡眠收据覆盖层会把刚进入的档位临时改成 quiet/sleep。
        # 只比较 start 时，覆盖结束后同一 start 不会再发事件，整段 free 机会被吞
        # （P1 单槽管线在 10:02/10:05 两端实测因此一条候选都没收到）。
        # 所以 (start, availability) 任一变化都算一次迁移。
        if previous != slot.get("start") or previous_avail != current_avail:
            day["last_start"] = slot.get("start")
            day["last_avail"] = current_avail
            day["updated_at"] = now.isoformat(timespec="minutes")
            self._save()
            events.append({"event": "enter", "at": now.strftime("%H:%M"),
                           "slot": slot, "index": index})
        return events

    def brief(self, now: datetime | None = None) -> dict[str, Any]:
        """当前状态摘要：注入判定/回复上下文用（几十字，别写长）。"""
        now = now or datetime.now()
        slot, index = self.slot_at(now)
        slots = self.slots(now)
        nxt = slots[index + 1] if index + 1 < len(slots) else None
        until = (
            f"{int(nxt['start']) // 60:02d}:{int(nxt['start']) % 60:02d}"
            if nxt else "24:00"
        )
        availability = str(slot.get("availability") or "free")
        out: dict[str, Any] = {
            "activity": slot.get("activity", ""),
            "location": slot.get("location", ""),
            "note": slot.get("note", ""),
            "availability": availability,
            "availability_label": AVAILABILITY_LABELS.get(availability, availability),
            "until": until,
            "next": (nxt or {}).get("activity", "睡觉"),
            "time": now.strftime("%H:%M"),
            "weekend": bool(self._day(now).get("weekend")),
        }
        receipt = self._receipt(now)
        if receipt:
            out["sleep"] = {
                key: receipt.get(key)
                for key in (
                    "day", "sleep_at", "wake_at", "slept_h", "target_h", "debt_h",
                    "interruptions", "quality", "oversleep", "recovering",
                    "recovering_minutes", "wake_until", "fresh",
                )
            }
            # 状态注入裁剪：只在起床/夜间/刚醒这几个窗口给，别每条消息都变状态汇报
            if (
                receipt.get("recovering")
                or 6 <= now.hour < 12
                or now.hour >= 21
            ):
                out["sleep_line"] = self._receipt_line(receipt, now)
        return out

    def allows_proactive(self, now: datetime | None = None) -> bool:
        return self.brief(now)["availability"] == "free"

    def day_summary(self, now: datetime | None = None) -> list[dict[str, Any]]:
        return self.slots(now)
