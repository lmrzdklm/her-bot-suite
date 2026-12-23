# -*- coding: utf-8 -*-
"""原文池（P0-③）：把 message_revisions 按天只读导出成本机兜底副本。

为什么要有它：会话文件/平台侧消息是唯一副本，一旦被删，压缩摘要和事实目录
再多也拼不回原话。原文池只做「本机只读兜底」，刻意**不进审阅队列、不上云、
不写任何记忆表**——它是最后能翻的底稿，不是记忆本身。

约定：
- 目录：默认 <插件目录>/raw_pool/YYYY-MM-DD.jsonl（可用 pool_dir 覆盖）；
- 日期：按插件时区（timeutil，小满=Asia/Shanghai）分天，库里存的是 UTC；
- 保留：最近 keep_days 天（默认 7，含今天），更早的删掉；
- 幂等：同一天重跑覆盖当天文件（先写 .tmp 再 os.replace）；
- 只读：sqlite3 以 mode=ro 打开，并 PRAGMA query_only=ON；
- 同一 message 的多个 revision 只留最新一条，避免编辑后重复。
"""
from __future__ import annotations
from .common import atomic_write as _atomic_write

import datetime as dt
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Iterable

DEFAULT_KEEP_DAYS = 7
_NAME_FMT = "%Y-%m-%d"


def _fallback_zone() -> dt.tzinfo:
    return dt.timezone(dt.timedelta(hours=8))


def _default_zone() -> dt.tzinfo:
    try:
        from . import timeutil  # 插件内统一时区（main.initialize 已 configure）

        return timeutil.zone()
    except Exception:
        return _fallback_zone()




def _to_local_text(value: Any, tz: dt.tzinfo) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(tz).isoformat(timespec="seconds")


def _as_date(value: Any) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value or "").strip()
    if not text:
        return dt.datetime.now(_default_zone()).date()
    return dt.date.fromisoformat(text[:10])


def _parse_file_day(path: Path) -> dt.date | None:
    try:
        return dt.date.fromisoformat(path.stem)
    except ValueError:
        return None


class RawPool:
    """按天保存原文的只读兜底池。"""

    def __init__(self, db_path: str | Path, pool_dir: str | Path | None = None,
                 keep_days: int = DEFAULT_KEEP_DAYS, tz: dt.tzinfo | None = None,
                 archive_dir: str | Path | None = None, archive_enabled: bool = True) -> None:
        self.db_path = Path(db_path)
        self.pool_dir = Path(pool_dir) if pool_dir is not None else (
            Path(__file__).resolve().parent.parent / "raw_pool")
        self.archive_dir = Path(archive_dir) if archive_dir is not None else (self.pool_dir.parent / "raw_archive")
        self.archive_enabled = bool(archive_enabled)
        self.keep_days = max(1, int(keep_days or DEFAULT_KEEP_DAYS))
        self.tz = tz or _default_zone()
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- 基础
    def day_of(self, value: Any = None) -> dt.date:
        return _as_date(value)

    def path_for(self, day: Any = None) -> Path:
        return self.pool_dir / (self.day_of(day).strftime(_NAME_FMT) + ".jsonl")

    def archive_path_for(self, day: Any = None) -> Path:
        return self.archive_dir / (self.day_of(day).strftime(_NAME_FMT) + ".jsonl")

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path.is_file():
            raise FileNotFoundError(str(self.db_path))
        uri = "file:%s?mode=ro" % str(self.db_path)
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only=ON")
        except sqlite3.DatabaseError:
            pass
        return connection

    def _utc_window(self, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
        start_local = dt.datetime.combine(day, dt.time.min, tzinfo=self.tz)
        end_local = start_local + dt.timedelta(days=1)
        utc = dt.timezone.utc
        return start_local.astimezone(utc), end_local.astimezone(utc)

    def _read_day(self, day: dt.date) -> list[sqlite3.Row]:
        start, end = self._utc_window(day)
        connection = self._connect()
        try:
            cursor = connection.execute(
                "SELECT m.message_id, m.revision_no, m.occurred_at, m.sender_id,"
                " m.sender_name, m.text, m.reply_to, s.conversation_id, s.platform"
                " FROM message_revisions m"
                " LEFT JOIN message_identities mi ON mi.message_id=m.message_id"
                " LEFT JOIN scopes s ON s.scope_id=mi.scope_id"
                " WHERE m.is_deleted=0 AND m.occurred_at>=? AND m.occurred_at<?"
                " ORDER BY m.occurred_at, m.revision_no",
                (start.isoformat(), end.isoformat()),
            )
            return list(cursor.fetchall())
        finally:
            connection.close()

    # ---------------------------------------------------------------- 导出
    def export_day(self, day: Any = None) -> dict[str, Any]:
        """导出某一天（默认今天），同一天重跑覆盖；返回 {date,path,count,bytes}。"""
        target = self.day_of(day)
        with self._lock:
            rows = self._read_day(target)
            latest: dict[str, sqlite3.Row] = {}
            for row in rows:
                message_id = str(row["message_id"])
                old = latest.get(message_id)
                if old is None or int(row["revision_no"] or 0) >= int(old["revision_no"] or 0):
                    latest[message_id] = row
            lines: list[str] = []
            for message_id, row in sorted(
                    latest.items(), key=lambda item: (str(item[1]["occurred_at"]), item[0])):
                line = {
                    "message_id": message_id,
                    "occurred_at": str(row["occurred_at"] or ""),
                    "local_time": _to_local_text(row["occurred_at"], self.tz),
                    "sender_id": str(row["sender_id"] or ""),
                    "sender_name": str(row["sender_name"] or ""),
                    "conversation_id": str(row["conversation_id"] or ""),
                    "platform": str(row["platform"] or ""),
                    "reply_to": str(row["reply_to"] or ""),
                    "text": str(row["text"] or ""),
                }
                lines.append(json.dumps(line, ensure_ascii=False, separators=(",", ":")))
            path = self.path_for(target)
            body = "\n".join(lines)
            if body:
                body += "\n"
            _atomic_write(path, body)
            return {"date": target.isoformat(), "path": str(path),
                    "count": len(lines), "bytes": path.stat().st_size}

    def export_recent(self, days: int = DEFAULT_KEEP_DAYS,
                      today: Any = None) -> dict[str, Any]:
        """导出最近 days 天（含今天）并顺带滚动清理。"""
        end = self.day_of(today)
        exported: list[dict[str, Any]] = []
        for back in range(max(1, int(days))):
            exported.append(self.export_day(end - dt.timedelta(days=back)))
        removed = self.prune(end)
        return {"exported": exported, "removed": removed,
                "keep_days": self.keep_days}

    def prune(self, today: Any = None) -> list[str]:
        """把超出保留窗口的日期文件移入长期书架（默认窗口 7 天，含今天）。

        2026-12-16（借 SurfCore 的“书架”）：以前直接删；现在先移进
        raw_archive/，当天文件已经是去重后的定稿，搬过去后永不自动删除。
        """
        end = self.day_of(today)
        cutoff = end - dt.timedelta(days=self.keep_days - 1)
        removed: list[str] = []
        with self._lock:
            if not self.pool_dir.is_dir():
                return removed
            for path in sorted(self.pool_dir.glob("*.jsonl")):
                file_day = _parse_file_day(path)
                if file_day is None:
                    continue
                if file_day < cutoff:
                    try:
                        if self.archive_enabled:
                            target = self.archive_path_for(file_day)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            if not target.exists():
                                os.replace(path, target)
                            else:
                                path.unlink()
                        else:
                            path.unlink()
                        removed.append(path.name)
                    except OSError:
                        continue
        return removed

    def archive_status(self) -> dict[str, Any]:
        """长期书架的粗略统计（只数文件，不读内容）。"""
        files: list[dict[str, Any]] = []
        if self.archive_enabled and self.archive_dir.is_dir():
            with self._lock:
                for path in sorted(self.archive_dir.glob("*.jsonl")):
                    file_day = _parse_file_day(path)
                    if file_day is None:
                        continue
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    files.append({"date": file_day.isoformat(), "bytes": size})
        return {"dir": str(self.archive_dir), "days": len(files),
                "bytes": sum(x["bytes"] for x in files),
                "oldest": files[0]["date"] if files else "",
                "newest": files[-1]["date"] if files else ""}

    def search(self, keyword: str, limit: int = 50,
               max_bytes: int = 64 * 1024 * 1024) -> list[dict[str, Any]]:
        """在 7 天原文池 + 长期书架里按关键字流式扫描（新→旧）。

        没有索引也能用；扫满 max_bytes 或拿够 limit 就停，避免拖垮手机。
        """
        needle = str(keyword or "").strip().casefold()
        if not needle:
            return []
        limit = max(1, min(int(limit or 50), 500))
        dirs = [self.pool_dir] + ([self.archive_dir] if self.archive_enabled else [])
        candidates: list[tuple[dt.date, Path, int]] = []
        for directory in dirs:
            if not directory.is_dir():
                continue
            for path in directory.glob("*.jsonl"):
                file_day = _parse_file_day(path)
                if file_day is None:
                    continue
                # 同一天池子优先（当天更新更全），其次书架
                candidates.append((file_day, path, 0 if directory == self.pool_dir else 1))
        candidates.sort(key=lambda item: (item[0], item[2]), reverse=True)
        hits: list[dict[str, Any]] = []
        seen_days: set[dt.date] = set()
        scanned = 0
        with self._lock:
            for file_day, path, _rank in candidates:
                if file_day in seen_days:
                    continue
                seen_days.add(file_day)
                try:
                    handle = open(path, "r", encoding="utf-8")
                except OSError:
                    continue
                with handle:
                    for raw in handle:
                        raw = raw.strip()
                        if not raw:
                            continue
                        scanned += len(raw.encode("utf-8", "ignore"))
                        try:
                            item = json.loads(raw)
                        except (ValueError, TypeError):
                            continue
                        haystack = " ".join(str(item.get(key) or "") for key in
                                            ("text", "sender_name", "conversation_id")).casefold()
                        if needle not in haystack:
                            continue
                        item["date"] = file_day.isoformat()
                        hits.append(item)
                        if len(hits) >= limit or scanned >= max_bytes:
                            return hits
                if scanned >= max_bytes:
                    break
        return hits

    # ---------------------------------------------------------------- 回查
    def lookup(self, day: Any, keyword: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """在本地某天的原文池里按关键字回查（关键词为空=列当天全部）。"""
        path = self.path_for(day)
        if not path.is_file():
            return []
        needle = str(keyword or "").strip().casefold()
        limit = max(1, min(int(limit or 50), 500))
        hits: list[dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if needle:
                    haystack = " ".join(str(item.get(key) or "") for key in
                                        ("text", "sender_name", "conversation_id")).casefold()
                    if needle not in haystack:
                        continue
                hits.append(item)
                if len(hits) >= limit:
                    break
        return hits

    def status(self) -> dict[str, Any]:
        """天数 / 条数 / 占用（不读 memory.db，只数本地文件）。"""
        files: list[dict[str, Any]] = []
        with self._lock:
            if self.pool_dir.is_dir():
                for path in sorted(self.pool_dir.glob("*.jsonl")):
                    file_day = _parse_file_day(path)
                    if file_day is None:
                        continue
                    count = 0
                    try:
                        with open(path, "r", encoding="utf-8") as handle:
                            count = sum(1 for line in handle if line.strip())
                        size = path.stat().st_size
                    except OSError:
                        continue
                    files.append({"date": file_day.isoformat(), "count": count,
                                  "bytes": size, "path": str(path)})
        archive = self.archive_status()
        return {
            "dir": str(self.pool_dir),
            "keep_days": self.keep_days,
            "days": len(files),
            "total_count": sum(item["count"] for item in files),
            "total_bytes": sum(item["bytes"] for item in files),
            "oldest": files[0]["date"] if files else "",
            "newest": files[-1]["date"] if files else "",
            "archive_dir": archive["dir"],
            "archive_days": archive["days"],
            "archive_bytes": archive["bytes"],
            "archive_oldest": archive["oldest"],
            "archive_newest": archive["newest"],
            "files": files,
        }


def _cli(argv: Iterable[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="原文池：按天只读导出/回查 message_revisions")
    parser.add_argument("--db", default=os.environ.get("LONGMEM_DB", ""), help="memory.db 路径")
    parser.add_argument("--dir", default="", help="原文池目录（默认插件目录/raw_pool）")
    parser.add_argument("action", nargs="?", default="status",
                        choices=["status", "export", "recent", "lookup", "prune", "search"])
    parser.add_argument("date", nargs="?", default="")
    parser.add_argument("keyword", nargs="?", default="")
    parser.add_argument("--keyword", dest="kw", default="")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.db:
        parser.print_help()
        return 2
    pool = RawPool(args.db, args.dir or None)
    if args.action == "export":
        print(json.dumps(pool.export_day(args.date or None), ensure_ascii=False))
    elif args.action == "recent":
        print(json.dumps(pool.export_recent(pool.keep_days), ensure_ascii=False))
    elif args.action == "lookup":
        if not args.date:
            print("lookup 需要日期 YYYY-MM-DD")
            return 2
        print(json.dumps(pool.lookup(args.date, args.keyword), ensure_ascii=False, indent=2))
    elif args.action == "prune":
        print(json.dumps({"removed": pool.prune(args.date or None)}, ensure_ascii=False))
    elif args.action == "search":
        kw = args.kw or args.keyword or args.date
        print(json.dumps(pool.search(kw, args.limit), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(pool.status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
