"""日记与消息缓存的 SQLite 存储层。

一个插件一份库，放在 AstrBot 的 ``data/plugin_data/astrbot_plugin_diary`` 下。
所有方法都是同步的，调用方用 ``asyncio.to_thread`` 包一层，避免阻塞事件循环。
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS diary (
    id TEXT PRIMARY KEY,
    tier TEXT NOT NULL DEFAULT 'normal',
    content TEXT NOT NULL,
    mood TEXT NOT NULL DEFAULT '',
    unsaid TEXT NOT NULL DEFAULT '',
    share TEXT NOT NULL DEFAULT 'guarded',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    extend_days INTEGER NOT NULL DEFAULT 0,
    extend_count INTEGER NOT NULL DEFAULT 0,
    last_extend_on TEXT NOT NULL DEFAULT '',
    warned_at TEXT NOT NULL DEFAULT '',
    hinted_at TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    shelve_reason TEXT NOT NULL DEFAULT '',
    shelved_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    origin_umo TEXT NOT NULL DEFAULT '',
    origin_name TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diary_status ON diary(status);
CREATE INDEX IF NOT EXISTS idx_diary_created ON diary(created_at);

CREATE TABLE IF NOT EXISTS diary_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT NOT NULL DEFAULT '',
    new_value TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_revision_entry ON diary_revisions(entry_id);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    umo TEXT NOT NULL DEFAULT '',
    session_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    sender_id TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def iso(value: datetime | None) -> str:
    """把时间写成可排序的 ISO 字符串。"""
    return value.isoformat(timespec="seconds") if value else ""


def parse(value: str | None) -> datetime | None:
    """解析库里的时间字符串，坏数据返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


@dataclass
class Entry:
    """一条日记。"""

    id: str
    tier: str
    content: str
    mood: str
    unsaid: str
    share: str
    created_at: datetime
    expires_at: datetime
    extend_days: int
    extend_count: int
    last_extend_on: str
    warned_at: datetime | None
    hinted_at: datetime | None
    reviewed_at: datetime | None
    status: str
    shelve_reason: str
    shelved_at: datetime | None
    deleted_at: datetime | None
    origin_umo: str
    origin_name: str
    updated_at: datetime

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Entry":
        """把一行记录转成 Entry。"""
        return cls(
            id=row["id"],
            tier=row["tier"],
            content=row["content"],
            mood=row["mood"],
            unsaid=row["unsaid"],
            share=row["share"],
            created_at=parse(row["created_at"]) or datetime.now().astimezone(),
            expires_at=parse(row["expires_at"]) or datetime.now().astimezone(),
            extend_days=int(row["extend_days"] or 0),
            extend_count=int(row["extend_count"] or 0),
            last_extend_on=row["last_extend_on"] or "",
            warned_at=parse(row["warned_at"]),
            hinted_at=parse(row["hinted_at"]),
            reviewed_at=parse(row["reviewed_at"]),
            status=row["status"],
            shelve_reason=row["shelve_reason"] or "",
            shelved_at=parse(row["shelved_at"]),
            deleted_at=parse(row["deleted_at"]),
            origin_umo=row["origin_umo"] or "",
            origin_name=row["origin_name"] or "",
            updated_at=parse(row["updated_at"]) or datetime.now().astimezone(),
        )


class DiaryStore:
    """日记、改写记录、消息缓存和元数据的读写入口。"""

    def __init__(self, db_path: Path | str) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, timeout=10
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        """关闭数据库连接。"""
        with self._lock:
            self._conn.close()

    # ---------------------------------------------------------------- 日记

    def create_entry(
        self,
        *,
        content: str,
        tier: str,
        mood: str = "",
        unsaid: str = "",
        share: str = "guarded",
        origin_umo: str = "",
        origin_name: str = "",
        now: datetime,
        extend_days: int = 0,
    ) -> Entry:
        """新建一条日记。

        Args:
            content: 正文。
            tier: 档位键。
            mood: 心情。
            unsaid: 没说出口的话。
            share: 跨会话可见度。
            origin_umo: 写下它的会话。
            origin_name: 会话的人话名字。
            now: 当前时间。
            extend_days: 初始延长天数（一般 0）。

        Returns:
            新建的 Entry。
        """
        from .tiers import expires_at as calc_expiry

        entry_id = uuid.uuid4().hex[:8]
        created = now
        with self._lock:
            while self._conn.execute(
                "SELECT 1 FROM diary WHERE id = ?", (entry_id,)
            ).fetchone():
                entry_id = uuid.uuid4().hex[:8]
            self._conn.execute(
                """
                INSERT INTO diary (
                    id, tier, content, mood, unsaid, share, created_at, expires_at,
                    extend_days, extend_count, last_extend_on, warned_at, hinted_at,
                    reviewed_at, status, shelve_reason, shelved_at, deleted_at,
                    origin_umo, origin_name, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    entry_id,
                    tier,
                    content,
                    mood,
                    unsaid,
                    share,
                    iso(created),
                    iso(calc_expiry(created, tier, extend_days)),
                    int(extend_days),
                    0,
                    "",
                    "",
                    "",
                    "",
                    "active",
                    "",
                    "",
                    "",
                    origin_umo,
                    origin_name,
                    iso(created),
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM diary WHERE id = ?", (entry_id,)
            ).fetchone()
        return Entry.from_row(row)

    def get(self, entry_id: str) -> Entry | None:
        """按 id 取一条日记。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM diary WHERE id = ?", (str(entry_id or "").strip(),)
            ).fetchone()
        return Entry.from_row(row) if row else None

    def list_entries(
        self,
        *,
        statuses: Iterable[str] = ("active", "shelved"),
        tier: str = "",
        limit: int = 500,
    ) -> list[Entry]:
        """按状态列出日记，新的在前。"""
        status_list = [str(s) for s in statuses]
        placeholders = ",".join("?" for _ in status_list) or "''"
        sql = f"SELECT * FROM diary WHERE status IN ({placeholders})"
        params: list[Any] = list(status_list)
        if tier:
            sql += " AND tier = ?"
            params.append(tier)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [Entry.from_row(row) for row in rows]

    def list_deleted(self, limit: int = 50) -> list[Entry]:
        """回收站里的日记。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM diary WHERE status = 'deleted' ORDER BY deleted_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [Entry.from_row(row) for row in rows]

    def update(self, entry_id: str, **fields: Any) -> Entry | None:
        """更新若干字段，时间字段可直接传 datetime。

        Args:
            entry_id: 日记 id。
            **fields: 要更新的列与值。

        Returns:
            更新后的 Entry；不存在时返回 None。
        """
        if not fields:
            return self.get(entry_id)
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key in {"created_at", "expires_at", "warned_at", "hinted_at", "reviewed_at", "shelved_at", "deleted_at", "updated_at"}:
                value = iso(value) if isinstance(value, (datetime, type(None))) else str(value)
            assignments.append(f"{key} = ?")
            values.append(value)
        values.append(str(entry_id))
        with self._lock:
            self._conn.execute(
                f"UPDATE diary SET {', '.join(assignments)} WHERE id = ?", values
            )
            self._conn.commit()
        return self.get(entry_id)

    def add_revision(
        self, entry_id: str, field: str, old_value: str, new_value: str, now: datetime
    ) -> None:
        """记一次改写，原文留底。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO diary_revisions (entry_id, field, old_value, new_value, created_at) VALUES (?,?,?,?,?)",
                (entry_id, field, old_value, new_value, iso(now)),
            )
            self._conn.commit()

    def revisions(self, entry_id: str) -> list[dict[str, Any]]:
        """某条日记的改 history。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM diary_revisions WHERE entry_id = ? ORDER BY id DESC",
                (entry_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def purge(self, entry_id: str) -> None:
        """彻底删除一条日记（含改写记录）。"""
        with self._lock:
            self._conn.execute("DELETE FROM diary WHERE id = ?", (entry_id,))
            self._conn.execute(
                "DELETE FROM diary_revisions WHERE entry_id = ?", (entry_id,)
            )
            self._conn.commit()

    def counts(self) -> dict[str, int]:
        """各状态数量，给 /日记 统计用。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM diary GROUP BY status"
            ).fetchall()
        result = {"active": 0, "shelved": 0, "deleted": 0}
        for row in rows:
            result[str(row["status"])] = int(row["n"])
        return result

    # ------------------------------------------------------------ 消息缓存

    def add_message(
        self,
        *,
        umo: str,
        session_name: str,
        role: str,
        sender_name: str,
        sender_id: str,
        content: str,
        now: datetime,
    ) -> None:
        """往短期缓存里写一条消息。"""
        text = str(content or "").strip()
        if not text:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages (umo, session_name, role, sender_name, sender_id, content, created_at) VALUES (?,?,?,?,?,?,?)",
                (umo, session_name, role, sender_name, sender_id, text[:2000], iso(now)),
            )
            self._conn.commit()

    def trim_messages(self, keep: int) -> None:
        """只保留最近 keep 条消息。"""
        keep = max(10, int(keep))
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE id <= (SELECT MAX(id) FROM messages) - ?",
                (keep,),
            )
            self._conn.commit()

    def recent_messages(self, limit: int = 300) -> list[dict[str, Any]]:
        """最近的若干条消息，旧的在前。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def message_count(self) -> int:
        """缓存里现有多少条消息。"""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()
        return int(row["n"] if row else 0)

    def recent_messages_for(self, umo: str, limit: int = 20) -> list[dict[str, Any]]:
        """某个会话最近的若干条消息，旧的在前。"""
        if not umo:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE umo = ? ORDER BY id DESC LIMIT ?",
                (umo, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def last_message_at(self, umo: str) -> datetime | None:
        """某个会话最后一次说话的时间。"""
        if not umo:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at FROM messages WHERE umo = ? ORDER BY id DESC LIMIT 1",
                (umo,),
            ).fetchone()
        return parse(row["created_at"]) if row else None

    def latest_private_umo(self) -> str:
        """最近一个私聊会话的 unified_msg_origin。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT umo FROM messages WHERE session_name LIKE '私聊%' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return str(row["umo"]) if row else ""

    # ---------------------------------------------------------------- meta

    def meta_get(self, key: str, default: str = "") -> str:
        """读一条元数据。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row else default

    def meta_set(self, key: str, value: str) -> None:
        """写一条元数据。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def entries_created_since(self, since: datetime, limit: int = 100) -> list[Entry]:
        """某时间之后写下的日记。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM diary WHERE created_at >= ? AND status != 'deleted' ORDER BY created_at DESC LIMIT ?",
                (iso(since), max(1, int(limit))),
            ).fetchall()
        return [Entry.from_row(row) for row in rows]


def days_ago(now: datetime, days: int) -> datetime:
    """now 往前 days 天。"""
    return now - timedelta(days=max(0, int(days)))
