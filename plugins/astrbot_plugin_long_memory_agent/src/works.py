# -*- coding: utf-8 -*-
"""成果箱（2026-11-30，借 astrbot_plugin_autonomous_companion 的「成果箱」思路，只借机制）。

先把作品存起来，主人点头才发出去——一次判断不等于一条消息。

- 落库：memory.db 的 `works` 表（正文、标题、状态、会话）；
- 落盘：`<插件数据目录>/作品/<work_id>.md`，便于主人直接看/备份；
- 发送不在这里做：模型只 `submit_work` 提单，主人用 `/longmem review ok <id>` 批准后，
  由 `_review_apply` 的 `work_send` 分支真正发出去（和遗忘/删除同一套审阅闸门）。
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any, Mapping

STATUSES = ("draft", "submitted", "sent", "dropped")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


class WorksBox:
    """作品库：存稿 / 列表 / 取稿 / 改状态。"""

    TABLE_SQL = (
        "CREATE TABLE IF NOT EXISTS works("
        "work_id TEXT PRIMARY KEY,"
        "scope_id TEXT NOT NULL DEFAULT '',"
        "title TEXT NOT NULL DEFAULT '',"
        "kind TEXT NOT NULL DEFAULT 'text',"
        "body TEXT NOT NULL DEFAULT '',"
        "status TEXT NOT NULL DEFAULT 'draft',"
        "created_at TEXT NOT NULL,"
        "updated_at TEXT NOT NULL,"
        "sent_at TEXT NOT NULL DEFAULT '',"
        "meta_json TEXT NOT NULL DEFAULT '{}')"
    )

    def __init__(self, storage: Any, root: str | Path | None = None) -> None:
        self.storage = storage
        self.root = Path(root) if root else Path(storage.path).parent
        self.folder = self.root / "作品"

    async def ensure_table(self) -> None:
        db = self.storage._conn()
        async with self.storage._write_lock:
            await db.execute(self.TABLE_SQL)
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_works_status ON works(status, created_at)")
            await db.commit()

    # ---------------------------------------------------------------- 写
    async def save(self, *, scope_id: str = "", title: str = "", body: str,
                   kind: str = "text", meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
        text = str(body or "")
        if not text.strip():
            raise ValueError("作品正文是空的")
        work_id = "w-%s" % uuid.uuid4().hex[:12]
        stamp = _now()
        title_text = " ".join(str(title or "").split())[:120] or text.strip().splitlines()[0][:40]
        db = self.storage._conn()
        async with self.storage._write_lock:
            await db.execute(
                "INSERT INTO works(work_id,scope_id,title,kind,body,status,created_at,"
                "updated_at,sent_at,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (work_id, str(scope_id or ""), title_text, str(kind or "text")[:20],
                 text, "draft", stamp, stamp, "",
                 json.dumps(dict(meta or {}), ensure_ascii=False)))
            await db.commit()
        card = self._write_card(work_id, title_text, kind, text)
        return {"work_id": work_id, "title": title_text, "status": "draft",
                "chars": len(text), "file": str(card)}

    def _write_card(self, work_id: str, title: str, kind: str, body: str) -> Path:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.folder / ("%s.md" % work_id)
            path.write_text(
                "# %s\n\n- id: `%s`\n- kind: %s\n- 存于: %s\n\n---\n\n%s\n" % (
                    title, work_id, kind, _now(), body),
                encoding="utf-8")
            return path
        except OSError:
            return Path("")

    # ---------------------------------------------------------------- 读
    async def list(self, *, status: str = "", limit: int = 20) -> list[dict[str, Any]]:
        db = self.storage._conn()
        limit = max(1, min(int(limit or 20), 100))
        status = str(status or "").strip()
        if status:
            cursor = await db.execute(
                "SELECT work_id,scope_id,title,kind,status,created_at,sent_at,"
                "length(body) AS chars FROM works WHERE status=? "
                "ORDER BY created_at DESC LIMIT ?", (status, limit))
        else:
            cursor = await db.execute(
                "SELECT work_id,scope_id,title,kind,status,created_at,sent_at,"
                "length(body) AS chars FROM works ORDER BY created_at DESC LIMIT ?",
                (limit,))
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get(self, work_id: str) -> dict[str, Any] | None:
        db = self.storage._conn()
        cursor = await db.execute("SELECT * FROM works WHERE work_id=?", (str(work_id),))
        row = await cursor.fetchone()
        return dict(row) if row else None

    # ---------------------------------------------------------------- 状态
    async def mark(self, work_id: str, status: str) -> bool:
        status = str(status or "").strip().lower()
        if status not in STATUSES:
            raise ValueError("未知状态：%s" % status)
        stamp = _now()
        db = self.storage._conn()
        async with self.storage._write_lock:
            cursor = await db.execute(
                "UPDATE works SET status=?, updated_at=?, sent_at=CASE WHEN ?='sent' "
                "THEN ? ELSE sent_at END WHERE work_id=?",
                (status, stamp, status, stamp, str(work_id)))
            await db.commit()
            return bool(getattr(cursor, "rowcount", 0))

    def sendable_text(self, work: Mapping[str, Any]) -> str:
        """发出去时的正文：标题 + 内容（标题短就带上，不重复）。"""
        title = str(work.get("title") or "").strip()
        body = str(work.get("body") or "").strip()
        if not title or body.startswith(title):
            return body
        return "《%s》\n%s" % (title, body)
