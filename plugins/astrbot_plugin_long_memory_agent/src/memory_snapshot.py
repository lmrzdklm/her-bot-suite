# -*- coding: utf-8 -*-
"""记忆库快照与回滚 + 人类可读 Markdown 快照（2026-12-16 / 2026-12-28）。

备份部分（SQLite 一致快照）：
- create_snapshot：用 sqlite backup API 给 memory.db 做一致快照，并保留最近 N 份；
- list_snapshots / restore_snapshot / apply_pending_restore。
2026-12-28：DEFAULT_KEEP 从 14 降到 3（每天备份 700MB，14 份把云端磁盘顶到 90%），
并新增 has_snapshot_since，避免重启一次就多生成一份当日快照。

Markdown 部分：
把 export_memory() 导出的同一份表数据渲染成人类可读 md，按会话与主题分组；
内容完全由数据决定、不含运行时时间戳：内容没变 write_if_changed() 不重写文件。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping

SNAPSHOT_GLOB = "memory-*.db"
PRE_RESTORE_PREFIX = "memory-prerestore-"
# 2026-12-28：14 份×700MB=10G 把云端磁盘顶到 90%；改为只留最近 3 份。
DEFAULT_KEEP = 3

KIND_LABELS = {
    "fact": "事实",
    "preference": "偏好",
    "relationship": "关系",
    "topic": "话题",
    "decision": "决定",
    "task": "任务",
    "rule": "规则",
    "conflict": "冲突",
}


def _clean(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _rows(tables: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    raw = tables.get(name) or []
    if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes, Mapping)):
        return [dict(row) for row in raw if isinstance(row, Mapping)]
    return []


def _scope_label(scope_row: Mapping[str, Any] | None, scope_id: str) -> str:
    row = scope_row or {}
    for key in ("display_name", "tag", "conversation_id"):
        text = _clean(row.get(key), 60)
        if text:
            return text
    return f"会话 {str(scope_id or '?')[:8]}"


def _render_group(lines: list[str], title: str, items: list[str]) -> None:
    if not items:
        return
    lines.append(f"### {title}（{len(items)}）")
    lines.extend(items)
    lines.append("")


def render(tables: Mapping[str, Any]) -> str:
    """把记忆导出表渲染成一份按会话/主题分组的 Markdown 文本。"""
    scopes = {str(row.get("scope_id") or ""): row for row in _rows(tables, "scopes")}
    entries = [row for row in _rows(tables, "catalog_entries")
               if str(row.get("status") or "active") == "active"]
    impressions = _rows(tables, "user_impressions")
    lexicon = _rows(tables, "group_lexicon")
    styles = _rows(tables, "group_style_rules")

    known_scopes = set(scopes)
    for group in (entries, impressions, lexicon, styles):
        for row in group:
            if row.get("scope_id"):
                known_scopes.add(str(row.get("scope_id")))
    ordered = sorted(known_scopes)

    by_scope: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for name, rows in (("entries", entries), ("impressions", impressions),
                       ("lexicon", lexicon), ("styles", styles)):
        for row in rows:
            sid = str(row.get("scope_id") or "")
            by_scope.setdefault(sid, {}).setdefault(name, []).append(row)

    lines: list[str] = [
        "# 记忆快照",
        "",
        "> 从记忆库导出的人类可读版本，按会话和主题分组，可直接翻阅；"
        "内容没变时不会重写本文件。完整的可导入记忆包请用 JSON 导出。",
        "",
        f"统计：记忆 {len(entries)} 条，人物印象 {len(impressions)} 条，"
        f"群内黑话 {len(lexicon)} 条，群说话风格 {len(styles)} 条。",
        "",
    ]

    rendered_any = False
    for sid in ordered:
        bucket = by_scope.get(sid) or {}
        scope_entries = bucket.get("entries") or []
        scope_impr = bucket.get("impressions") or []
        scope_lex = bucket.get("lexicon") or []
        scope_styles = bucket.get("styles") or []
        if not (scope_entries or scope_impr or scope_lex or scope_styles):
            continue
        rendered_any = True
        lines.append(f"## {_scope_label(scopes.get(sid), sid)}")
        lines.append("")

        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in scope_entries:
            grouped.setdefault(str(row.get("kind") or "other"), []).append(row)
        for kind in sorted(grouped, key=lambda k: (k not in KIND_LABELS, k)):
            rows = sorted(grouped[kind],
                          key=lambda r: (-float(r.get("importance") or 0),
                                         str(r.get("subject") or "")))
            items = []
            for row in rows:
                subject = _clean(row.get("subject"), 120)
                value = _clean(row.get("value"), 400)
                if not value:
                    continue
                prefix = f"**{subject}**：" if subject and subject != value else ""
                updated = str(row.get("updated_at") or "")[:10]
                suffix = f"（{updated}）" if updated else ""
                items.append(f"- {prefix}{value}{suffix}")
            _render_group(lines, KIND_LABELS.get(kind, kind), items)

        if scope_impr:
            items = []
            for row in sorted(scope_impr, key=lambda r: str(r.get("display_name") or r.get("user_id") or "")):
                text = _clean(row.get("impression"), 400)
                if not text:
                    continue
                who = _clean(row.get("display_name") or row.get("user_id"), 60) or "某人"
                items.append(f"- **{who}**：{text}")
            _render_group(lines, "人物印象", items)

        if scope_lex:
            items = []
            for row in sorted(scope_lex, key=lambda r: str(r.get("term") or "")):
                term = _clean(row.get("term"), 80)
                meaning = _clean(row.get("meaning"), 200)
                if term and meaning:
                    items.append(f"- **{_clean(term, 80)}**：{meaning}")
            _render_group(lines, "群内黑话", items)

        if scope_styles:
            items = []
            for row in sorted(scope_styles, key=lambda r: str(r.get("situation") or "")):
                situation = _clean(row.get("situation"), 80)
                style = _clean(row.get("style"), 200)
                if style:
                    items.append(f"- {situation + ' → ' if situation else ''}{style}")
            _render_group(lines, "群说话风格", items)

    if not rendered_any:  # 只有头部、没有任何会话内容
        lines.append("（记忆库目前是空的。）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_if_changed(path: Path | str, text: str) -> bool:
    """内容与磁盘一致就不重写；返回是否真的写了。"""
    target = Path(path)
    try:
        if target.exists() and target.read_text(encoding="utf-8") == text:
            return False
    except Exception:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    return True


def snapshot_from_rows(rows: Mapping[str, Any]) -> str:
    """便捷入口：接受 memory_export 同构的表字典。"""
    return render(rows)


# ---------------------------------------------------------------------------
# SQLite 一致快照与回滚（原有功能，2026-12-28 合并回本模块）
# ---------------------------------------------------------------------------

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


def has_snapshot_since(backup_dir: str | Path, since_ts: float, *, label: str = "") -> bool:
    """备份目录里是否已有 mtime >= since_ts 的指定标签快照（label 为空匹配全部）。"""
    suffix = f"-{label}.db" if label else ".db"
    for path in _snapshot_files(Path(backup_dir)):
        if not path.name.endswith(suffix):
            continue
        try:
            if path.stat().st_mtime >= float(since_ts):
                return True
        except OSError:
            continue
    return False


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
