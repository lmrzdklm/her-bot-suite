# -*- coding: utf-8 -*-
"""长期项目 / 爱好进度（2026-12-22 借 companion 的 hobbies+growth 机制）。

- 一个项目绑定一个生活活动名（例如「自由时间」），心跳按实际经过分钟累计；
- 每个步骤有分钟数，够时长就推进下一步；中断只保留进度、不重来；
- 全部步骤完成后记一条里程碑（带时间），项目标记完成；
- 状态落盘 JSON（原子写），纯规则、不调模型、不碰其他状态文件。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

try:
    from . import timeutil
except Exception:  # pragma: no cover - 顶层直接 import 时
    import timeutil  # type: ignore

DEFAULT_PROJECTS: tuple[dict[str, Any], ...] = (
    {
        "id": "drawing",
        "name": "画画",
        "activity": "自由时间",
        "steps": [
            {"name": "线稿", "minutes": 30},
            {"name": "上色", "minutes": 30},
            {"name": "收尾", "minutes": 30},
        ],
    },
)


def _now_iso(now: Any = None) -> str:
    moment = now or timeutil.now()
    try:
        return moment.astimezone(timeutil.zone()).isoformat(timespec="seconds")
    except Exception:
        return str(moment)


class HobbyProjects:
    """长期项目的进度账本。"""

    def __init__(self, path: Path | str, projects: Iterable[dict[str, Any]] | None = None,
                 *, seed_defaults: bool = True, max_minutes_per_tick: float = 180.0) -> None:
        self.path = Path(path)
        self.max_minutes_per_tick = max(1.0, float(max_minutes_per_tick))
        self.data: dict[str, Any] = {"projects": []}
        existed = self.path.exists()
        self.load()
        if not existed and not self.data.get("projects") and seed_defaults:
            self.data = {"projects": [self._normalize(p) for p in (projects or DEFAULT_PROJECTS)]}
            self.save()

    # ── 存取 ──────────────────────────────────────────────
    def _normalize(self, raw: dict[str, Any]) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        for item in raw.get("steps") or []:
            if not isinstance(item, dict):
                continue
            steps.append({
                "name": str(item.get("name") or "步骤"),
                "minutes": max(1.0, float(item.get("minutes") or 30)),
            })
        if not steps:
            steps = [{"name": "完成", "minutes": 30}]
        project_id = str(raw.get("id") or raw.get("name") or "project").strip() or "project"
        return {
            "id": project_id,
            "name": str(raw.get("name") or project_id),
            "activity": str(raw.get("activity") or "").strip(),
            "steps": steps,
            "completed_steps": max(0, min(int(raw.get("completed_steps") or 0), len(steps))),
            "minutes_in_step": max(0.0, float(raw.get("minutes_in_step") or 0.0)),
            "started_at": raw.get("started_at"),
            "finished_at": raw.get("finished_at"),
            "milestones": list(raw.get("milestones") or []),
        }

    def load(self) -> None:
        try:
            if self.path.is_file():
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                projects = payload.get("projects") if isinstance(payload, dict) else None
                if isinstance(projects, list):
                    self.data = {"projects": [self._normalize(p) for p in projects if isinstance(p, dict)]}
        except Exception:
            self.data = {"projects": []}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".hobby_", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass

    # ── 查询 ──────────────────────────────────────────────
    def projects(self) -> list[dict[str, Any]]:
        return list(self.data.get("projects") or [])

    def active(self, activity: str | None = None) -> list[dict[str, Any]]:
        rows = [p for p in self.projects() if not p.get("finished_at")]
        if activity is not None:
            rows = [p for p in rows if p.get("activity") == activity]
        return rows

    def summary(self) -> str:
        parts: list[str] = []
        for p in self.projects():
            steps = p.get("steps") or []
            idx = int(p.get("completed_steps") or 0)
            if p.get("finished_at"):
                parts.append("%s（已完成）" % p.get("name"))
            elif idx < len(steps):
                step = steps[idx]
                done = float(p.get("minutes_in_step") or 0.0)
                total = float(step.get("minutes") or 0.0)
                parts.append("%s（%s %.0f/%.0f 分钟）" % (
                    p.get("name"), step.get("name"), done, total))
            else:
                parts.append(str(p.get("name")))
        return "；".join(parts)

    # ── 推进 ──────────────────────────────────────────────
    def tick(self, activity: str, minutes: float, now: Any = None) -> list[dict[str, Any]]:
        """按当前活动累计分钟；返回事件（step_done / project_done）。"""
        minutes = min(max(0.0, float(minutes)), self.max_minutes_per_tick)
        events: list[dict[str, Any]] = []
        if minutes <= 0:
            return events
        changed = False
        for p in self.data.get("projects") or []:
            if p.get("finished_at") or p.get("activity") != activity:
                continue
            changed = True
            if not p.get("started_at"):
                p["started_at"] = _now_iso(now)
            remaining = minutes
            while remaining > 0:
                idx = int(p.get("completed_steps") or 0)
                steps = p.get("steps") or []
                if idx >= len(steps):
                    self._finish(p, now, events)
                    break
                step = steps[idx]
                need = max(0.0, float(step.get("minutes") or 0.0) - float(p.get("minutes_in_step") or 0.0))
                if remaining >= need:
                    remaining -= need
                    p["completed_steps"] = idx + 1
                    p["minutes_in_step"] = 0.0
                    events.append({
                        "type": "step_done", "project_id": p["id"],
                        "project": p["name"], "step": step.get("name"),
                    })
                    if int(p["completed_steps"]) >= len(steps):
                        self._finish(p, now, events)
                else:
                    p["minutes_in_step"] = float(p.get("minutes_in_step") or 0.0) + remaining
                    remaining = 0.0
        if changed:
            self.save()
        return events

    def _finish(self, p: dict[str, Any], now: Any, events: list[dict[str, Any]]) -> None:
        stamp = _now_iso(now)
        if not p.get("finished_at"):
            p["finished_at"] = stamp
            p["completed_steps"] = len(p.get("steps") or [])
            milestone = {"kind": "project_done", "name": p.get("name"), "at": stamp}
            p.setdefault("milestones", []).append(milestone)
            events.append({
                "type": "project_done", "project_id": p["id"],
                "project": p.get("name"), "at": stamp,
            })
