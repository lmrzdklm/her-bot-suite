# -*- coding: utf-8 -*-
"""只读面板的命令队列契约（2026-12-22 借 companion 的 ui_commands/*.json + done 回执）。

- 面板/外部只写 `ui_commands/<id>.json`，不直接改状态；
- 宿主 `consume(handler)` 执行白名单命令，然后先写 `ui_commands/done/<id>.json`
  （补 status / handled_at / error），再删 pending 文件；
- 每个 id 至多执行一次：未知结果不重放；解析失败也进 done 并标 error，方便排查。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _safe_id(text: str) -> str:
    cleaned = "".join(ch for ch in str(text or "") if ch.isalnum() or ch in "-_.")
    return cleaned or ("cmd-" + uuid.uuid4().hex[:12])


class CommandQueue:
    def __init__(self, root: Path | str, *, allowed: Iterable[str] = (),
                 pending_dir: str = "ui_commands", done_subdir: str = "done") -> None:
        self.root = Path(root)
        self.dir = self.root / pending_dir
        self.done_dir = self.dir / done_subdir
        self.allowed = frozenset(str(x) for x in (allowed or ()))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.done_dir.mkdir(parents=True, exist_ok=True)

    def submit(self, cmd: str, params: dict[str, Any] | None = None,
               *, cmd_id: str | None = None, now: float | None = None) -> Path:
        name = str(cmd or "").strip()
        if not name:
            raise ValueError("空命令")
        if self.allowed and name not in self.allowed:
            raise ValueError("命令不在白名单：%s" % name)
        cid = _safe_id(cmd_id or ("panel-%d-%s" % (
            int((now if now is not None else time.time()) * 1000), uuid.uuid4().hex[:8])))
        record = {
            "id": cid,
            "cmd": name,
            "params": dict(params or {}),
            "at": float(now if now is not None else time.time()),
        }
        path = self.dir / (cid + ".json")
        _atomic_write(path, record)
        return path

    def list_pending(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(payload, dict):
                rows.append(payload)
        return rows

    def list_done(self, limit: int = 50) -> list[dict[str, Any]]:
        files = sorted(self.done_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        rows: list[dict[str, Any]] = []
        for path in files[: max(0, int(limit))]:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(payload, dict):
                rows.append(payload)
        return rows

    def consume(self, handler: Callable[[str, dict[str, Any]], Any]) -> list[dict[str, Any]]:
        """执行所有 pending 命令；返回每条的结果。handler 抛错也只记 error，不阻塞后续。"""
        results: list[dict[str, Any]] = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("命令文件不是 JSON 对象")
            except Exception as error:
                record = {"id": path.stem, "cmd": "", "params": {}}
                result = dict(record)
                result.update({"status": "error", "handled_at": time.time(),
                               "error": "解析失败：%s" % str(error)[:160]})
                _atomic_write(self.done_dir / path.name, result)
                try:
                    path.unlink()
                except OSError:
                    pass
                results.append(result)
                continue
            cmd = str(record.get("cmd") or "").strip()
            params = record.get("params") if isinstance(record.get("params"), dict) else {}
            status, error_text, output = "ok", "", None
            if not cmd:
                status, error_text = "error", "缺少 cmd"
            elif self.allowed and cmd not in self.allowed:
                status, error_text = "error", "命令不在白名单：%s" % cmd
            else:
                try:
                    output = handler(cmd, params)
                except Exception as error:  # noqa: BLE001 单条失败不阻塞队列
                    status, error_text = "error", str(error)[:200]
            result = dict(record)
            result.update({"status": status, "handled_at": time.time(), "error": error_text})
            if output is not None:
                try:
                    json.dumps(output)
                    result["output"] = output
                except Exception:
                    result["output"] = str(output)[:300]
            # 先写 done 回执，再删 pending：崩溃最坏是重复 pending，但不会丢回执
            _atomic_write(self.done_dir / path.name, result)
            try:
                path.unlink()
            except OSError:
                pass
            results.append(result)
        return results
