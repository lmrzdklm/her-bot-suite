# -*- coding: utf-8 -*-
"""身体状态存档与「离线补推」。

借 `Tlr18348452080-hub/soma`（MIT）`soma.mjs` 的 dump/load/catchUp 语义，Python 重写：

- 状态关一次 App 不能归零：`dump()` 带时间戳，`load()` 把离线那段按 **固定 60 秒一步** 补推；
- 补推上限 24h——不用「按真实秒差走」是因为存档里压着一点接触时，0.05 秒一步会把
  24 小时拆成一百七十万步；
- 慢变量是「按天走」的：睡眠债、能量、渴。它们不决定此刻感觉，决定这几天过成什么样。

这里只放三个慢变量（常量取自 soma README/源码）+ 一个通用通道注册口，
后面接激素/张力等通道不用改存档格式。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import time

STEP_SECONDS = 60          # 固定步长
MAX_OFFLINE_SECONDS = 24 * 3600
SLEEP_DEBT_CAP_HOURS = 48.0
SLEEP_DEBT_ACCRUE_PER_HOUR = 0.6    # 醒过 16h 起开始累积
SLEEP_DEBT_REPAY_PER_HOUR = 0.9     # 睡着时偿还
AWAKE_HOURS_BEFORE_DEBT = 16.0
ENERGY_REST_PER_DAY = 0.18          # 一天静息掉 0.18
MEAL_ENERGY_BASE = 0.03
MEAL_ENERGY_PER_CARB = 0.05
THIRST_PER_HOUR = 0.04

STATE_VERSION = 1


class BodyState:
    """一副慢变量的状态机 + 落盘/补推。纯离线，不依赖 AstrBot 运行时。"""

    def __init__(self) -> None:
        self.t = 0.0                 # 内部秒表（只增）
        self.asleep = False
        self.channels: dict[str, dict] = {
            "sleep_debt": {"debt_hours": 0.0, "awake_hours": 0.0},
            "energy": {"level": 1.0},
            "thirst": {"level": 0.0},
        }

    # ── 事件 ──────────────────────────────────────────────
    def sleep(self) -> None:
        self.asleep = True
        self.channels["sleep_debt"]["awake_hours"] = 0.0

    def wake(self) -> None:
        self.asleep = False

    def eat(self, carb: float = 1.0) -> None:
        add = MEAL_ENERGY_BASE + MEAL_ENERGY_PER_CARB * max(0.0, float(carb))
        energy = self.channels["energy"]
        energy["level"] = min(1.0, energy["level"] + add)

    def drink(self) -> None:
        self.channels["thirst"]["level"] = 0.0

    def exert(self, level: float = 0.5, seconds: float = 60.0) -> None:
        """运动：额外掉能量、涨渴（粗略线性，够用即可）。"""
        hours = max(0.0, float(seconds)) / 3600.0
        drain = 0.25 * max(0.0, min(1.0, float(level))) * hours
        energy = self.channels["energy"]
        energy["level"] = max(0.0, energy["level"] - drain)
        thirst = self.channels["thirst"]
        thirst["level"] = min(1.0, thirst["level"] + 2.0 * drain)

    # ── 时间推进 ──────────────────────────────────────────
    def tick(self, seconds: float) -> None:
        """按真实时间推进一段（内部固定 60 秒一步拼出来）。"""
        self.catch_up(seconds)

    def catch_up(self, seconds: float, step: float = STEP_SECONDS) -> int:
        """把 seconds 秒按 step 一步推完；返回实际步数（便于测试/日志）。"""
        left = max(0.0, float(seconds or 0.0))
        step = max(1.0, float(step))
        steps = 0
        while left > 1e-9:
            h = min(step, left)
            left -= h
            self.t += h
            self._advance(h)
            steps += 1
        return steps

    def _advance(self, h: float) -> None:
        hours = h / 3600.0
        debt = self.channels["sleep_debt"]
        if self.asleep:
            debt["awake_hours"] = 0.0
            debt["debt_hours"] = max(0.0, debt["debt_hours"] - SLEEP_DEBT_REPAY_PER_HOUR * hours)
        else:
            debt["awake_hours"] += hours
            if debt["awake_hours"] > AWAKE_HOURS_BEFORE_DEBT:
                debt["debt_hours"] = min(
                    SLEEP_DEBT_CAP_HOURS,
                    debt["debt_hours"] + SLEEP_DEBT_ACCRUE_PER_HOUR * hours)
        energy = self.channels["energy"]
        energy["level"] = max(0.0, energy["level"] - ENERGY_REST_PER_DAY * hours / 24.0)
        thirst = self.channels["thirst"]
        if not self.asleep:
            thirst["level"] = min(1.0, thirst["level"] + THIRST_PER_HOUR * hours)

    # ── 存档 ──────────────────────────────────────────────
    def dump(self, now_unix: float | None = None) -> dict:
        return {
            "v": STATE_VERSION,
            "at": float(now_unix if now_unix is not None else time.time()),
            "t": self.t,
            "asleep": self.asleep,
            "channels": copy.deepcopy(self.channels),
        }

    def load(self, data: dict | None, now_unix: float | None = None) -> "BodyState":
        """读档；顺带把离线那段时间按 60 秒一步补推（上限 24h）。"""
        if not isinstance(data, dict):
            return self
        self.t = float(data.get("t", 0.0) or 0.0)
        self.asleep = bool(data.get("asleep", False))
        channels = data.get("channels")
        if isinstance(channels, dict):
            for name, value in channels.items():
                if isinstance(value, dict):
                    self.channels.setdefault(name, {}).update(copy.deepcopy(value))
        gap = 0.0
        try:
            gap = float(now_unix if now_unix is not None else time.time()) - float(data.get("at") or 0.0)
        except (TypeError, ValueError):
            gap = 0.0
        if gap > 1.0:
            self.catch_up(min(gap, MAX_OFFLINE_SECONDS))
        return self

    def save(self, path: str, now_unix: float | None = None) -> None:
        """原子落盘：先写临时文件再 replace，避免写一半断电留坏档。"""
        payload = json.dumps(self.dump(now_unix), ensure_ascii=False, indent=1)
        directory = os.path.dirname(os.path.abspath(path)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".body-state-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @classmethod
    def load_file(cls, path: str, now_unix: float | None = None) -> "BodyState":
        state = cls()
        if not os.path.exists(path):
            return state
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return state   # 坏档当新档，绝不因存档炸掉主流程
        return state.load(data, now_unix)


# 词档（soma fmtWords 口径：注入只给人能感到的说法，不报数字）
AWAKE_LONG_HOURS = 14.0      # [A] 醒过 14h 起说「醒着很久了」（真人醒 16h 左右才明显困）
AWAKE_TOO_LONG_HOURS = 20.0  # [A] 醒过 20h 起说「醒得太久了」
DEBT_SOME_HOURS = 3.0        # [A] 缺觉 3h 起算「缺觉」
DEBT_MUCH_HOURS = 8.0        # [A] 缺觉 8h 起算「很缺觉」
ENERGY_LOW = 0.40            # [A]
THIRST_SOME = 0.50           # [A]
THIRST_MUCH = 0.80           # [A]


def summary_words(state: BodyState) -> str:
    """一行「词版」状态（接线用）：只给形容词，不报数字。

    比 `summary()` 多一条「醒着很久了」——数字版里的 `清醒 N h` 有信息，
    词版不给就丢了，而劝睡/收场正好靠它。
    """
    debt = state.channels["sleep_debt"]["debt_hours"]
    awake = state.channels["sleep_debt"]["awake_hours"]
    energy = state.channels["energy"]["level"]
    thirst = state.channels["thirst"]["level"]
    bits = []
    if not state.asleep:
        if awake >= AWAKE_TOO_LONG_HOURS:
            bits.append("醒得太久了，快撑不住")
        elif awake >= AWAKE_LONG_HOURS:
            bits.append("醒着很久了")
    if debt >= DEBT_MUCH_HOURS:
        bits.append("很缺觉")
    elif debt >= DEBT_SOME_HOURS:
        bits.append("缺觉")
    if energy <= ENERGY_LOW:
        bits.append("提不起劲")
    if thirst >= THIRST_MUCH:
        bits.append("渴得慌")
    elif thirst >= THIRST_SOME:
        bits.append("渴")
    if state.asleep:
        bits.insert(0, "睡着")
    return "；".join(bits) if bits else "状态正常"


def summary(state: BodyState) -> str:
    """一行状态摘要（注入提示词用）。"""
    debt = state.channels["sleep_debt"]["debt_hours"]
    energy = state.channels["energy"]["level"]
    thirst = state.channels["thirst"]["level"]
    bits = []
    if debt >= 6:
        bits.append(f"缺觉{debt:.0f}h")
    if energy <= 0.4:
        bits.append(f"能量{energy:.0%}")
    if thirst >= 0.6:
        bits.append(f"渴{thirst:.0%}")
    if not bits:
        return "状态正常"
    return "；".join(bits)
