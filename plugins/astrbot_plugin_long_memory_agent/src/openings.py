# -*- coding: utf-8 -*-
"""手账·开口约定（2026-11-30，借 astrbot_plugin_autonomous_companion 的「手账」思路，只借机制）。

一次性的「到点开口」约定：bot 自己约好「今晚问问 TA 那个项目怎么样了」「明早记得问
昨晚的梦」，到点由任务队列的 reply 任务把它说出来。

复用现有任务队列，不新开一套调度：
- 约定就是 `kind="reply"` 的任务，`source="opening"`；
- `window={"after": 现在, "before": 到点+宽限}`：**过期没有补发、也不会挤占名额**
  （TaskQueue.claim_due 会把超了 before 的直接置 expired）；
- 同一会话一次只跑一个（TaskQueue 自带的队列语义），多个约定自然排队。

只负责「解析时间 + 建任务」，发送走 TaskQueue 现有的 reply 处理器。
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from . import timeutil

OPENING_SOURCE = "opening"
OPENING_TITLE = "手账开口"

_REL_RE = re.compile(r"^\+?\s*(\d+(?:\.\d+)?)\s*([mhd])\s*$", re.I)
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def parse_moment(value: str, now: dt.datetime | None = None) -> dt.datetime:
    """把用户/bot 说的「什么时候」解析成本地 aware datetime。

    支持：`30m` `2h` `1d`（相对）、`+30m`、`21:30`（今天这个点，过了就明天）、
    `2026-11-30 21:30` / ISO 串（此时区无关，按 timeutil 规则解析）。
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("没给时间")
    moment_now = now or timeutil.now()
    match = _REL_RE.match(text)
    if match:
        amount = float(match.group(1))
        unit = match.group(2).lower()
        delta = {
            "m": dt.timedelta(minutes=amount),
            "h": dt.timedelta(hours=amount),
            "d": dt.timedelta(days=amount),
        }[unit]
        return moment_now + delta
    match = _HHMM_RE.match(text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("时间不在 0:00–23:59 内：%s" % text)
        target = moment_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= moment_now:
            target = target + dt.timedelta(days=1)
        return target
    parsed = timeutil.parse(text)
    if parsed is None:
        raise ValueError("时间格式看不懂：%s（用 30m / 21:30 / 2026-11-30 21:30）" % text)
    return parsed.astimezone(timeutil.zone())


def build_window(moment: dt.datetime, grace_hours: float = 6.0,
                 now: dt.datetime | None = None) -> dict[str, Any]:
    """约定的有效窗口：从现在到「到点 + 宽限」。过窗即作废，不补发。"""
    moment_now = now or timeutil.now()
    after = min(moment_now, moment).astimezone(dt.timezone.utc)
    grace = max(0.0, float(grace_hours or 0.0))
    before = (moment + dt.timedelta(hours=grace)).astimezone(dt.timezone.utc)
    return {"after": after.isoformat(), "before": before.isoformat()}


async def create_opening(queue: Any, *, text: str, at: str, scope: str = "",
                         conversation: str = "", grace_hours: float = 6.0,
                         priority: int = 2) -> tuple[Any, dt.datetime]:
    """建一个开口约定任务；返回 (task, 本地到点时间)。"""
    body = " ".join(str(text or "").split())
    if not body:
        raise ValueError("约定的内容不能为空")
    moment = parse_moment(at)
    window = build_window(moment, grace_hours)
    task = await queue.add(
        "reply",
        detail=body[:800],
        title=OPENING_TITLE,
        scope_id=scope or "",
        conversation=conversation or "",
        priority=max(-5, min(5, int(priority))),
        run_at=moment.astimezone(dt.timezone.utc).isoformat(),
        max_runs=1,
        window=window,
        source=OPENING_SOURCE,
    )
    return task, moment


def is_opening(task: Any) -> bool:
    return str(getattr(task, "source", "") or "") == OPENING_SOURCE
