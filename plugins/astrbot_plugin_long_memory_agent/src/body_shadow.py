# -*- coding: utf-8 -*-
"""身体影子（影子模式）：把体感/触觉痕迹推进、落盘、渲染成词版。

口径来自 2026-11-30 的离线对比（notes/body渲染-对比-20261130.md）：

- 走 **词版**：一行形容词 + 两轮定性差值，**不报任何数字**；
- 睡眠推断：距上次活动 ≥4 小时按「睡了」补推（最多 10 小时），醒来补一口水；
- 触觉只用严格词表（`parse_touch_strict`），且只认私聊：群里 1833 条只该认 3 条；
- 全程 best-effort：任何异常只记 warning，绝不影响主流程，也不碰 memory.db。

影子模式只推进 + 记日志，不注入提示词；注入要等主人看一天日志后再说。
"""
from __future__ import annotations

import json
import os
import tempfile
import time

from .body_state import BodyState, summary_words
from .sleep_decay import TraceMemory
from .touchwords import PARTS, parse_touch_strict

SLEEP_GAP_SECONDS = 4 * 3600      # 静默这么久 → 当作睡了
SLEEP_MAX_SECONDS = 10 * 3600     # 一次最多补这么多睡
MAX_ADVANCE_SECONDS = 24 * 3600   # 和 BodyState 的离线上限同口径

# 只用来推慢变量，误判也只影响影子日志；保守口径：「吃/喝 + 明确的食物词」才算
EAT_VERB = "吃"
EAT_FOODS = ("饭", "面", "菜", "东西", "零食", "面包", "汉堡", "火锅", "外卖", "粥",
             "饺子", "包子", "水果", "鸡蛋", "牛奶", "烧烤")
DRINK_VERB = "喝"
DRINK_THINGS = ("水", "奶茶", "咖啡", "饮料", "茶", "牛奶", "汽水", "汤")


def _eat_hint(text: str) -> bool:
    return EAT_VERB in text and any(word in text for word in EAT_FOODS)


def _drink_hint(text: str) -> bool:
    return DRINK_VERB in text and any(word in text for word in DRINK_THINGS)

PART_LABEL: dict[str, str] = {}
for _zh, _pid in PARTS:
    PART_LABEL.setdefault(_pid, _zh)


def _atomic_write_json(path: str, payload: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".body-shadow-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _part_label(part: str) -> str:
    return PART_LABEL.get(str(part or ""), str(part or "") or "身上")


class BodyShadow:
    """一小份「她现在的身体感觉」，能推进、能落盘、能说成一句话。"""

    def __init__(self, directory: str, logger=None) -> None:
        self.logger = logger
        self.dir = directory
        self.state_path = os.path.join(directory, "body.json")
        self.trace_path = os.path.join(directory, "traces.json")
        self.state = BodyState()
        self.traces = TraceMemory()
        self.last_activity = 0.0
        self.last_ranks: dict[str, int] = {}
        self.last_text = ""
        self._load()

    # ── 日志 ──────────────────────────────────────────────
    def _log(self, msg: str, *args) -> None:
        try:
            if self.logger is not None:
                self.logger.info("身体影子：" + msg, *args)
        except Exception:
            pass

    # ── 存档 ──────────────────────────────────────────────
    def _load(self) -> None:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                data = json.load(fh)
            at = float(data.get("at") or 0.0)
            # 用存档时刻读档：补推由 _advance 自己按「睡没睡」决定，不让 load 先按醒着推一遍
            self.state = BodyState.load(data, now_unix=at)
            self.last_activity = at
        except Exception:
            self.state = BodyState()
            self.last_activity = 0.0
        try:
            with open(self.trace_path, encoding="utf-8") as fh:
                self.traces = TraceMemory().restore(json.load(fh))
        except Exception:
            self.traces = TraceMemory()

    def _save(self, now: float) -> None:
        try:
            self.state.save(self.state_path, now)
        except Exception as error:
            self._log("状态落盘失败（%s）", str(error)[:60])
        try:
            _atomic_write_json(self.trace_path, self.traces.dump())
        except Exception as error:
            self._log("痕迹落盘失败（%s）", str(error)[:60])

    # ── 时间推进 ──────────────────────────────────────────
    def _advance(self, now: float) -> None:
        if self.last_activity <= 0:
            self.last_activity = float(now)
            return
        gap = min(max(0.0, float(now) - float(self.last_activity)), MAX_ADVANCE_SECONDS)
        if gap <= 1.0:
            self.last_activity = float(now)
            return
        try:
            if gap >= SLEEP_GAP_SECONDS:
                slept = min(gap, SLEEP_MAX_SECONDS)
                self.state.sleep()
                self.state.catch_up(slept)
                self.state.wake()
                self.state.drink()
                # 2026-12-01 睡眠分期（soma 三件套补最后一段）：一晚按 90 分钟一个周期，
                # 约 3/4 慢波（深睡巩固 S）+ 1/4 REM（把情绪从这件事里剥掉）。
                # 原来只传 depth=1.0，REM 削情绪这条路径从没走过。
                remain = slept
                while remain > 1.0:
                    cycle = min(remain, 90 * 60.0)
                    deep = cycle * 0.75
                    self.traces.step(deep, depth=1.0)
                    self.traces.step(cycle - deep, depth=0.2, stage="REM")
                    remain -= cycle
                dropped = self.traces.drop_faded()
                self._log("补推 %.1f 小时，按睡着算（分期+REM）%s",
                          slept / 3600.0, "，淡掉 %d 条痕迹" % dropped if dropped else "")
            else:
                self.state.catch_up(gap)
                self.traces.step(gap)
                dropped = self.traces.drop_faded()
                if dropped:
                    self._log("淡掉 %d 条痕迹", dropped)
        finally:
            self.last_activity = float(now)

    # ── 吃进来 ────────────────────────────────────────────
    def observe(self, text: str, *, private: bool = False, owner: bool = False,
                now: float | None = None) -> bool:
        try:
            now = float(now if now is not None else time.time())
            self._advance(now)
            body_text = str(text or "")
            if private and body_text:
                for event in parse_touch_strict(body_text):
                    self.traces.note(event, t=self.traces.t)
                if owner:
                    if _drink_hint(body_text):
                        self.state.drink()
                    elif _eat_hint(body_text):
                        self.state.eat()
            self.last_activity = now
            self._save(now)
            return True
        except Exception as error:
            self._log("observe 跳过（%s）", str(error)[:80])
            return False

    # ── 分档与差值 ────────────────────────────────────────
    def _ranks(self) -> dict[str, int]:
        channels = self.state.channels
        debt = float(channels["sleep_debt"]["debt_hours"])
        awake = float(channels["sleep_debt"]["awake_hours"])
        energy = float(channels["energy"]["level"])
        thirst = float(channels["thirst"]["level"])
        tired = 0
        if awake >= 14.0 or debt >= 3.0 or energy <= 0.40:
            tired = max(tired, 1)
        if awake >= 20.0 or debt >= 8.0 or energy <= 0.20:
            tired = max(tired, 2)
        thirsty = 0
        if thirst >= 0.50:
            thirsty = 1
        if thirst >= 0.80:
            thirsty = 2
        vigor = 0
        if energy <= 0.60:
            vigor = 1
        if energy <= 0.40 or self.state.asleep:
            vigor = 2
        return {"累": tired, "渴": thirsty, "劲": vigor}

    @staticmethod
    def _diff(old: dict[str, int], new: dict[str, int]) -> str:
        if not old:
            return ""
        bits: list[str] = []
        delta = new.get("累", 0) - old.get("累", 0)
        if delta >= 2:
            bits.append("明显更累了")
        elif delta == 1:
            bits.append("好像更累一点")
        elif delta == -1:
            bits.append("没刚才那么累了")
        elif delta <= -2:
            bits.append("缓过来不少")
        delta = new.get("渴", 0) - old.get("渴", 0)
        if delta >= 2:
            bits.append("渴得厉害了")
        elif delta == 1:
            bits.append("有点渴了")
        elif delta <= -1:
            bits.append("没那么渴了")
        delta = new.get("劲", 0) - old.get("劲", 0)
        if delta >= 1:
            bits.append("更提不起劲")
        elif delta <= -1:
            bits.append("缓过来一点劲")
        return "；".join(bits) if bits else "没什么变化"

    # ── 说出来 ────────────────────────────────────────────
    def render(self, now: float | None = None) -> dict:
        try:
            now = float(now if now is not None else time.time())
            self._advance(now)
            words = summary_words(self.state)
            try:
                trace_line = self.traces.line(t=self.traces.t, label=_part_label)
            except Exception:
                trace_line = ""
            body = "；".join(piece for piece in (words, trace_line) if piece)
            ranks = self._ranks()
            since = self._diff(self.last_ranks, ranks)
            self.last_ranks = ranks
            text = "[body] " + body
            if since:
                text += "\n[since] " + since
            self.last_text = text
            self._save(now)
            return {"body": body, "words": words, "trace": trace_line,
                    "since": since, "text": text, "asleep": bool(self.state.asleep)}
        except Exception as error:
            self._log("render 跳过（%s）", str(error)[:80])
            return {"body": "", "words": "", "trace": "", "since": "",
                    "text": "", "asleep": False}

    # ── 只读快照（排查用） ────────────────────────────────
    def recency_value(self, now: float | None = None):
        """最清楚那条痕迹的 R（0~1）；没有痕迹返回 None。给三层温度影子用。"""
        try:
            trace = self.traces.best(float(now) if now is not None else self.traces.t)
            return float(trace["R"]) if trace else None
        except Exception:
            return None

    def snapshot(self) -> dict:
        try:
            channels = self.state.channels
            return {
                "asleep": bool(self.state.asleep),
                "last_activity": self.last_activity,
                "sleep_debt_hours": round(float(channels["sleep_debt"]["debt_hours"]), 2),
                "awake_hours": round(float(channels["sleep_debt"]["awake_hours"]), 2),
                "energy": round(float(channels["energy"]["level"]), 3),
                "thirst": round(float(channels["thirst"]["level"]), 3),
                "traces": len(self.traces.traces),
                "last_text": self.last_text,
            }
        except Exception as error:
            return {"error": str(error)[:80]}


def make(directory: str, logger=None) -> BodyShadow:
    """给 main.py 用的构造口（失败也不抛）。"""
    try:
        return BodyShadow(directory, logger)
    except Exception:
        return BodyShadow(directory, None)
