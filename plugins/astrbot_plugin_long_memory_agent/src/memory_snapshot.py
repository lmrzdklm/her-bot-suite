# -*- coding: utf-8 -*-
"""记忆库快照与回滚（2026-12-16，借 SurfCore 视频里的“刀”思路）。

只做三件事：
- create_snapshot：用 sqlite backup API 给 memory.db 做一致快照，并保留最近 N 份；
- list_snapshots：列出现有快照；
- restore_snapshot：先给当前库留一份安全副本，再用快照覆盖。

注意：restore_snapshot 不能在一个正在写的连接上热切；插件里走“待回滚标记”，
下次启动 Storage 打开之前执行。CLI 也要先停 bot 再回滚。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

SNAPSHOT_GLOB = "memory-*.db"
PRE_RESTORE_PREFIX = "memory-prerestore-"
DEFAULT_KEEP = 14


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _backup_api(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    src = sqlite3.connect(str(source), timeout=10.0)
    dst = sqlite3.connect(str(tmp), timeout=10.0)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    os.replace(tmp, target)


def _snapshot_files(backup_dir: Path) -> list[Path]:
    if not backup_dir.is_dir():
        return []
    files = [p for p in backup_dir.glob(SNAPSHOT_GLOB) if p.is_file() and p.name.endswith(".db")]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return files


def prune_snapshots(backup_dir: str | Path, keep: int = DEFAULT_KEEP) -> list[str]:
    directory = Path(backup_dir)
    keep = max(1, int(keep or DEFAULT_KEEP))
    removed: list[str] = []
    for path in _snapshot_files(directory)[keep:]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            continue
    return removed


def create_snapshot(db_path: str | Path, backup_dir: str | Path, *,
                    keep: int = DEFAULT_KEEP, label: str = "") -> dict[str, Any]:
    db = Path(db_path)
    if not db.is_file():
        raise FileNotFoundError(str(db))
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = _stamp()
    suffix = ("-" + "".join(ch for ch in str(label or "") if ch.isalnum())[:24]) if label else ""
    target = directory / f"memory-{stamp}{suffix}.db"
    counter = 1
    while target.exists():
        target = directory / f"memory-{stamp}{suffix}-{counter}.db"
        counter += 1
    _backup_api(db, target)
    removed = prune_snapshots(directory, keep)
    return {"path": str(target), "name": target.name, "bytes": target.stat().st_size,
            "removed": removed}


def list_snapshots(backup_dir: str | Path) -> list[dict[str, Any]]:
    directory = Path(backup_dir)
    rows: list[dict[str, Any]] = []
    for path in _snapshot_files(directory):
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append({"name": path.name, "path": str(path), "bytes": stat.st_size,
                     "mtime": dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc).isoformat(timespec="seconds")})
    return rows


def restore_snapshot(db_path: str | Path, snapshot: str | Path, *,
                     safety_copy: bool = True) -> dict[str, Any]:
    db = Path(db_path)
    src = Path(snapshot)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    backup_dir = src.parent
    safety = ""
    if safety_copy and db.is_file():
        target = backup_dir / f"{PRE_RESTORE_PREFIX}{_stamp()}.db"
        _backup_api(db, target)
        safety = str(target)
    _backup_api(src, db)
    for suffix in ("-wal", "-shm"):
        extra = db.with_name(db.name + suffix)
        if extra.exists():
            try:
                extra.unlink()
            except OSError:
                pass
    return {"restored": str(db), "from": str(src), "safety": safety}


def write_restore_pending(marker_path: str | Path, snapshot_name: str) -> dict[str, Any]:
    marker = Path(marker_path)
    payload = {"snapshot": str(snapshot_name), "queued_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    tmp = marker.with_name(marker.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, marker)
    return payload


def apply_pending_restore(db_path: str | Path, backup_dir: str | Path,
                          marker_path: str | Path) -> dict[str, Any] | None:
    marker = Path(marker_path)
    if not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        name = str(payload.get("snapshot") or "").strip()
        if not name:
            marker.unlink(missing_ok=True)
            return None
        snapshot = Path(backup_dir) / name
        if not snapshot.is_file():
            marker.unlink(missing_ok=True)
            return None
        result = restore_snapshot(db_path, snapshot, safety_copy=True)
        marker.unlink(missing_ok=True)
        return result
    except Exception:
        # 标记留着，下次再试；不要静默吞掉后假装成功
        raise
