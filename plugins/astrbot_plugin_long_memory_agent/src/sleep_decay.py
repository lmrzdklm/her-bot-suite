# -*- coding: utf-8 -*-
"""睡眠感知的「淡忘曲线」：刚才碰过的地方，之后会以变淡的形式继续存在。

借 `Tlr18348452080-hub/soma`（MIT）`channels/memory.mjs` 移植成 Python。三条核心：

1. **一条曲线**：R = exp(-Δt / S)。R 是「现在还多清楚」，S 是「这条淡忘曲线有多稳」（秒）。
2. **睡眠巩固**：深睡（N3，depth > 0.2）期间 S 指数增长——不是记住更多，是不容易忘；
   **睡着的时间不计入衰减钟**（梦里没干扰，记性不掉）。
3. **REM 削情绪**：事实还在，扎人的部分被钝化（emo 下降）。
   还有间隔效应：同一处隔久了再碰一次，S 涨得更多；淡到快没了又被碰 → 重新认得比原来更牢。

纯函数 + 一个小状态容器，不依赖 AstrBot 运行时，也不碰 memory.db。
"""
from __future__ import annotations

import math

MIN = 60
HOUR = 3600
DAY = 86400

FLOOR = 0.02            # 低于这条线：淡忘（不是删掉，是变成残影）
MAX_S = 7 * DAY         # 再稳的记性也有上限（30 天太宽：真实群里几小时前就被说成「刚才」）
CAP = 240               # 同时挂着的 trace 上限

PAINFUL = {"cut", "bruise", "cramp", "menses", "climax"}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return low if value < low else high if value > high else value


def salience(event: dict) -> float:
    """这一下有多值得记住（0 = 不记）。"""
    kind = str(event.get("type") or "")
    if kind == "touch":
        force = float(event.get("forceN", event.get("force", 1)) or 1)
        sharp = 1.15 if event.get("contact") in ("tip", "edge") else 1.0
        return clamp(0.12 + 0.88 * clamp(force / 20.0) * sharp)
    if kind == "stroke":
        return 0.45
    if kind == "hug":
        return 0.75
    if kind == "cut":
        return 1.0
    if kind == "bruise":
        return 0.7
    if kind == "cramp":
        return clamp(0.5 + 0.5 * float(event.get("level", 0.5) or 0.5))
    if kind == "menses":
        return 0.8
    if kind == "climax":
        return 1.0
    if kind == "intimate":
        return clamp(0.3 + 1.4 * float(event.get("amount", 0.1) or 0.1))
    if kind == "eat":
        return 0.28
    if kind == "drink":
        return 0.3
    if kind in ("sleep", "wake", "swallow", "hear", "see"):
        return 0.0
    if kind == "exert":
        return clamp(0.15 + 0.4 * float(event.get("level", 0.5) or 0.5))
    if kind == "rest":
        return 0.15
    if kind == "scratch":
        return 0.25
    if kind in ("toilet", "pee"):
        return 0.3
    if kind == "release":
        return 0.15
    if kind == "pad":
        return 0.2
    if kind == "wipe":
        return 0.1
    return 0.0


def initial_stability(sal: float, painful: bool) -> float:
    """起手稳定度（秒）：显著性 → S；疼的那类记牢一点（情绪唤醒增强巩固）。"""
    base = 60.0 + 1800.0 * math.pow(clamp(sal), 1.6)
    return base * (2.2 if painful else 1.0)


class TraceMemory:
    """一小撮「刚才发生过什么」的痕迹，能存档、能补推、能说成一句话。"""

    def __init__(self) -> None:
        self.traces: list[dict] = []
        self.by_key: dict[str, dict] = {}
        self.forgot = 0
        self.off = 0.0          # 睡着的那段不计入衰减钟
        self.t = 0.0

    # ── 曲线 ──────────────────────────────────────────────
    def effective_now(self, t: float | None = None) -> float:
        return float(self.t if t is None else t) - self.off

    def recency(self, trace: dict, now: float | None = None) -> float:
        now = self.effective_now(now)
        delta = max(0.0, now - float(trace.get("last", 0.0)))
        return math.exp(-delta / max(1.0, float(trace.get("S", 1.0))))

    def live(self, t: float | None = None) -> list[dict]:
        out = [dict(trace, R=self.recency(trace, t)) for trace in self.traces]
        out = [trace for trace in out if trace["R"] >= FLOOR]
        out.sort(key=lambda trace: trace["R"], reverse=True)
        return out

    def best(self, t: float | None = None) -> dict | None:
        live = self.live(t)
        return live[0] if live else None

    # ── 记下来 ────────────────────────────────────────────
    def note(self, event: dict, t: float | None = None) -> None:
        sal = salience(event)
        if sal <= 0:
            return
        now = float(self.t if t is None else t)
        key = f"{event.get('type')}:{event.get('part', '')}"
        old = self.by_key.get(key)
        if old is not None:
            gap = now - float(old["last"])
            r = self.recency(old, now)
            # 间隔效应：隔得越久，重复一次涨得越多；刚碰过又碰几乎不涨
            spacing = clamp(math.log2(1.0 + gap / 60.0) / 6.0, 0.05, 1.0)
            revive = 1.7 if r < 0.25 else 1.0
            # 间隔效应只在「确实有点忘了」时生效：还很清楚（R 接近 1）就说明这次回忆没费力，
            # 再乘 S 会把稳定度一路顶到上限，导致几小时前的触碰一直显示成「刚才」。
            effort = 1.0 - clamp(r)
            old["S"] = min(MAX_S, float(old["S"]) * (1.0 + 0.85 * spacing * revive * effort))
            old["last"] = now
            old["reps"] = int(old.get("reps", 1)) + 1
            old["sal"] = max(float(old.get("sal", 0.0)), sal)
            old["ev"] = dict(event)
            return

        painful = event.get("type") in PAINFUL or (
            event.get("type") == "touch" and float(event.get("forceN", event.get("force", 0)) or 0) >= 15)
        trace = {
            "key": key,
            "type": event.get("type", ""),
            "part": event.get("part", ""),
            "S": initial_stability(sal, painful),
            "last": now,
            "reps": 1,
            "sal": sal,
            "emo": 1.0 if painful else 0.3,
            "ev": dict(event),
        }
        self.traces.append(trace)
        self.by_key[key] = trace
        if len(self.traces) > CAP:
            self.sweep()

    def sweep(self) -> None:
        """超上限时丢最淡的几条（不删数据，只是不再占着这层）。"""
        if len(self.traces) <= CAP:
            return
        scored = sorted(self.traces, key=lambda trace: self.recency(trace))
        drop = set(id(trace) for trace in scored[: len(self.traces) - CAP])
        self.traces = [trace for trace in self.traces if id(trace) not in drop]
        self.by_key = {trace["key"]: trace for trace in self.traces}

    def drop_faded(self) -> int:
        """清掉已经淡到底的 trace，返回条数。"""
        before = len(self.traces)
        self.traces = [trace for trace in self.traces
                       if self.recency(trace) >= FLOOR]
        self.by_key = {trace["key"]: trace for trace in self.traces}
        dropped = before - len(self.traces)
        self.forgot += dropped
        return dropped

    # ── 时间推进（睡眠感知） ──────────────────────────────
    def step(self, seconds: float, depth: float = 0.0, stage: str = "") -> None:
        """推进 seconds 秒；depth 0~1 是深睡程度，stage 是睡眠分期（REM 时削情绪）。"""
        h = max(0.0, float(seconds))
        self.t += h
        depth = clamp(float(depth or 0.0))
        # 睡着的时间不进衰减钟：醒来后从睡前的样子继续
        if depth > 0.0:
            self.off += h * clamp(depth / 0.45)
        # 深睡巩固：S 指数增长（慢波睡眠干的就是这个）
        if depth > 0.2:
            gain = math.exp((h / HOUR) * 0.35 * clamp((depth - 0.2) / 0.5))
            for trace in self.traces:
                trace["S"] = min(MAX_S, float(trace["S"]) * gain)
        # REM：把情绪从这件事里剥掉一部分（事实还在，扎人的部分钝了）
        if stage == "REM":
            k = 1.0 - math.exp(-h / 900.0)
            for trace in self.traces:
                emo = float(trace.get("emo", 0.0))
                if emo > 0:
                    trace["emo"] = max(0.0, emo - emo * k)
        if len(self.traces) > CAP:
            self.sweep()

    # ── 说出来 ────────────────────────────────────────────
    def line(self, t: float | None = None, label=None) -> str:
        """一句话说「刚才发生过什么」——必须按真实间隔分档，不能一律说「刚才」。

        R 只说明「还多清楚」，不说明「多久之前」：放着不管，R 高也可能已经是十几个小时前。
        """
        trace = self.best(t)
        if trace is None:
            return "刚才那点事已经想不太起来了" if self.forgot else ""
        part = label(trace.get("part")) if callable(label) else (trace.get("part") or "身上")
        recency = trace["R"]
        # 说「多久之前」必须用真实时钟：effective_now 扣掉了睡眠段（那是给 R 用的），
        # 拿它算间隔会把睡了 9 小时当成「刚过 4 小时」。
        age = max(0.0, float(self.t if t is None else t) - float(trace.get("last", 0.0)))
        if age < 30 * MIN:
            if recency >= 0.55:
                return f"刚才{part}那儿还留着被碰过的感觉"
            if recency >= 0.22:
                return f"{part}那儿还有点被碰过的余味"
            return f"隐约记得{part}被碰过"
        if age < 6 * HOUR:
            if recency >= 0.30:
                return f"早些时候{part}那儿被碰过，现在还有点感觉"
            return f"早些时候{part}被碰过，已经不太清楚了"
        if age < DAY:
            return f"记得几个小时前{part}被碰过"
        return f"很久以前{part}被碰过，只剩一点印象"

    def read(self, t: float | None = None) -> dict:
        live = self.live(t)
        top = [{
            "what": f"{trace.get('part') or '身上'}·{trace.get('type')}",
            "R": round(trace["R"], 4),
            "stable_s": round(float(trace["S"]), 1),
            "half_life_s": round(float(trace["S"]) * math.log(2), 1),
            "reps": int(trace.get("reps", 1)),
            "age_s": round(max(0.0, float(self.t if t is None else t) - float(trace.get("last", 0.0))), 1),
        } for trace in live[:3]]
        return {
            "count": len(live),
            "strength": round(live[0]["R"], 4) if live else 0.0,
            "top": top,
            "forgot": self.forgot,
            "line": self.line(t),
        }

    # ── 存档 ──────────────────────────────────────────────
    def dump(self) -> dict:
        return {
            "traces": [{
                "k": trace["key"], "ty": trace["type"], "p": trace.get("part", ""),
                "S": trace["S"], "last": trace["last"], "reps": trace.get("reps", 1),
                "sal": trace.get("sal", 0.0), "emo": trace.get("emo", 0.0), "ev": trace.get("ev", {}),
            } for trace in self.traces],
            "forgot": self.forgot,
            "off": self.off,
            "t": self.t,
        }

    def restore(self, data: dict | None) -> "TraceMemory":
        if not isinstance(data, dict):
            return self
        self.forgot = int(data.get("forgot", 0) or 0)
        self.off = float(data.get("off", 0.0) or 0.0)
        self.t = float(data.get("t", 0.0) or 0.0)
        self.traces = []
        self.by_key = {}
        for item in data.get("traces") or []:
            if not isinstance(item, dict):
                continue
            try:
                stability = float(item.get("S"))
            except (TypeError, ValueError):
                continue
            trace = {
                "key": item.get("k", ""),
                "type": item.get("ty", ""),
                "part": item.get("p", ""),
                "S": stability,
                "last": float(item.get("last", 0.0) or 0.0),
                "reps": int(item.get("reps", 1) or 1),
                "sal": float(item.get("sal", 0.3) or 0.3),
                "emo": float(item.get("emo", 0.3) or 0.3),
                "ev": dict(item.get("ev") or {}),
            }
            self.traces.append(trace)
            self.by_key[trace["key"]] = trace
        return self
