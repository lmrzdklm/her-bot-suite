# -*- coding: utf-8 -*-
"""审阅闸门（P0-③）：只拦「不可逆 / 会删旧内容」的动作。

边界（重要）：普通事实写入、压缩摘要照常放行；只有下面这些动作进闸门：
- fact_supersede：新事实取代旧事实（旧值会被盖掉）；
- fact_archive：事实归档/遗忘（不再进上下文）；
- summary_archive：摘要归档（记忆蒸馏的 forget）；
- night_candidate：值夜候选入柜；
- bulk_delete：批量删减记忆（按人/按时间段/整群/清空）。

设计取舍：
- submit() 只落盘、不生效；返回 pending。force=True 才直接放行，并在日志里标 forced。
- 队列是追加写的 jsonl；审批/驳回时整表原子重写（先 .tmp 再 replace）。
- 每次变更都重写 review_gate_state.json，cron/值夜脚本/外部工具只读它就能
  知道「今天还有几批没审」，**不需要改 cron**。
- 审批时由调用方传 apply(entry) 执行真正的落库；本模块不 import storage，
  方便离线测试，也避免把「审阅」和「执行」耦合死。
"""
from __future__ import annotations
from .common import atomic_write as _atomic_write

import contextlib
import datetime as dt
import inspect
import json
import os
import threading
import uuid

try:                     # 2026-11-28：跨进程锁（Windows 没有 fcntl，降级成进程内锁）
    import fcntl
except ImportError:      # pragma: no cover
    fcntl = None  # type: ignore[assignment]
from pathlib import Path
from typing import Any, Callable, Mapping

DEFAULT_TZ = dt.timezone(dt.timedelta(hours=8))

# 这些是唯一允许进闸门的类型；普通 kind 会被 submit 直接拒收（边界守卫）。
IRREVERSIBLE_TYPES: dict[str, str] = {
    "fact_supersede": "事实取代旧值",
    "fact_archive": "事实归档/遗忘",
    "summary_archive": "摘要归档（记忆蒸馏）",
    "night_candidate": "值夜候选入柜",
    "bulk_delete": "批量删减记忆",
    "work_send": "成果箱发送作品",
    # 2026-12-17 规则联动：体检按「不记群娱乐/机器人」规则收的总票
    "rule_archive": "规则清理（一次归档多条记忆）",
    "skill_archive": "规则清理（停用违规自学习技能）",
    # 2026-12-26 借 48 SkillHone：人格变更只提议，主人批准后才生效
    "persona_update": "人格设定变更（批准后生效）",
    # 2026-12-26 Auto Dream：日/周/月自省提案（批准后只记入自省档案，不改库）
    "dream_proposal": "自动自省提案（批准后记入自省档案）",
    # 2026-12-26 重复旧记忆合并：批准后合成一条，其余旧条目归档保留（不删）
    "memory_merge": "重复旧记忆合并（批准后合成一条，原条目归档保留）",
    # 2026-12-28 表达学习审批（借 private_companion）：新学的群风格/黑话先记候选，
    # 主人批准后才注入运行时，避免学歪的表达直接生效。
    "style_rule_bind": "群说话风格（批准后才注入）",
    "lexicon_bind": "群黑话释义（批准后才注入）",
}

_TYPE_ALIASES = {
    "catalog_forget": "fact_archive",
    "memory_forget": "fact_archive",
    "forget_fact": "fact_archive",
    "summary_forget": "summary_archive",
    "forget_summary": "summary_archive",
    "night": "night_candidate",
    "night_candidates": "night_candidate",
    "bulk_delete_memory": "bulk_delete",
    "delete_bulk": "bulk_delete",
    "work": "work_send",
    "send_work": "work_send",
    "works": "work_send",
    "persona": "persona_update",
    "persona_change": "persona_update",
    "dream": "dream_proposal",
    "auto_dream": "dream_proposal",
    "merge_memory": "memory_merge",
    "memory_dedupe": "memory_merge",
    "merge": "memory_merge",
    "style_bind": "style_rule_bind",
    "style_rule": "style_rule_bind",
    "lexicon": "lexicon_bind",
    "lexicon_meaning": "lexicon_bind",
}


def _default_zone() -> dt.tzinfo:
    try:
        from . import timeutil

        return timeutil.zone()
    except Exception:
        return DEFAULT_TZ




def _as_date(value: Any, tz: dt.tzinfo) -> dt.date:
    if isinstance(value, dt.datetime):
        moment = value
        return (moment.astimezone(tz) if moment.tzinfo else moment.replace(tzinfo=tz)).date()
    if isinstance(value, dt.date):
        return value
    text = str(value or "").strip()
    if not text:
        return dt.datetime.now(tz).date()
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return dt.datetime.now(tz).date()


def _entry_date(entry: Mapping[str, Any], tz: dt.tzinfo) -> dt.date | None:
    moment = _parse_moment(entry.get("created_at"))
    if moment is None:
        return None
    return moment.astimezone(tz).date()


def _parse_moment(value: Any) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def _clip(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


class ReviewGate:
    """P/review_pending.jsonl 的读写与审批状态机。"""

    def __init__(self, queue_path: str | Path | None = None,
                 tz: dt.tzinfo | None = None) -> None:
        self.queue_path = Path(queue_path) if queue_path is not None else (
            Path(__file__).resolve().parent.parent / "review_pending.jsonl")
        self.state_path = self.queue_path.with_name("review_gate_state.json")
        self.log_path = self.queue_path.with_name("review_gate.log")
        self.tz = tz or _default_zone()
        self._lock = threading.RLock()

    @contextlib.contextmanager
    def _file_lock(self):
        """跨进程互斥（2026-11-28 补）：队列/状态文件可能被 bot、WebUI、
        外部脚本同时改（cron 的值夜只读，但面板批量删除会写），进程内 RLock
        挡不住别的进程。用 flock 锁在队列旁的 .lock 文件上，拿不到就等。"""
        if fcntl is None:
            yield
            return
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.queue_path.with_name(self.queue_path.name + ".lock")
        handle = open(lock_path, "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    # ---------------------------------------------------------------- 基础 IO
    def _now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    def _load_entries(self) -> list[dict[str, Any]]:
        if not self.queue_path.is_file():
            return []
        entries: list[dict[str, Any]] = []
        try:
            with open(self.queue_path, "r", encoding="utf-8") as handle:
                for raw in handle:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        item = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(item, dict) and item.get("id"):
                        entries.append(item)
        except OSError:
            return []
        return entries

    def _save_entries(self, entries: list[dict[str, Any]]) -> None:
        body = "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
                       for item in entries)
        _atomic_write(self.queue_path, body)

    def _append_entry(self, entry: Mapping[str, Any]) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.queue_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(entry), ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _log(self, action: str, entry: Mapping[str, Any] | None = None,
             actor: str = "", note: str = "") -> None:
        record = {
            "ts": self._now().isoformat(timespec="seconds"),
            "action": action,
            "id": str((entry or {}).get("id") or ""),
            "type": str((entry or {}).get("type") or ""),
            "source": _clip((entry or {}).get("source"), 120),
            "actor": str(actor or ""),
            "note": _clip(note, 200),
        }
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            pass

    # ---------------------------------------------------------------- 状态快照
    def _snapshot(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        pending = [item for item in entries if str(item.get("status")) == "pending"]
        today = self._now().date()
        unreviewed_today = 0
        by_type: dict[str, int] = {}
        for item in pending:
            by_type[str(item.get("type") or "?")] = by_type.get(str(item.get("type") or "?"), 0) + 1
            if _entry_date(item, self.tz) == today:
                unreviewed_today += 1
        pending.sort(key=lambda item: str(item.get("created_at") or ""))
        return {
            "updated_at": self._now().isoformat(timespec="seconds"),
            "queue": str(self.queue_path),
            "pending": len(pending),
            "pending_by_type": by_type,
            "unreviewed_today": unreviewed_today,
            "oldest_pending": str(pending[0].get("id") or "") if pending else "",
            "total_entries": len(entries),
        }

    def _write_state(self, entries: list[dict[str, Any]],
                     last_action: str = "") -> dict[str, Any]:
        snapshot = self._snapshot(entries)
        if last_action:
            snapshot["last_action"] = last_action
        try:
            _atomic_write(self.state_path,
                          json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
        except OSError:
            pass
        return snapshot

    def status(self) -> dict[str, Any]:
        with self._lock:
            entries = self._load_entries()
            return self._write_state(entries, "status")

    def read_state(self) -> dict[str, Any]:
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    # ---------------------------------------------------------------- 提交
    def normalize_type(self, kind: str) -> str:
        value = str(kind or "").strip().lower()
        return _TYPE_ALIASES.get(value, value)

    def submit(self, kind: str, source: str = "", preview: str = "",
               evidence: Mapping[str, Any] | None = None, *, force: bool = False,
               actor: str = "") -> dict[str, Any]:
        """提交一个不可逆动作。

        - force=False：落待审（status=pending），**不生效**；
        - force=True：直接放行（status=forced），日志标 forced；
        - 普通写入/压缩摘要类型的 kind 会被拒绝（ValueError），调用方应直接执行。
        """
        entry_type = self.normalize_type(kind)
        if entry_type not in IRREVERSIBLE_TYPES:
            raise ValueError("该动作不属于不可逆类型，不应进审阅闸门：%s" % kind)
        now = self._now()
        entry_id = "rv-%s-%s" % (now.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:6])
        entry: dict[str, Any] = {
            "id": entry_id,
            "type": entry_type,
            "created_at": now.isoformat(timespec="seconds"),
            "source": _clip(source, 200),
            "preview": _clip(preview, 240),
            "evidence": dict(evidence or {}),
            "status": "forced" if force else "pending",
        }
        if force:
            entry["forced"] = True
            entry["forced_at"] = entry["created_at"]
            entry["actor"] = str(actor or "")
        with self._lock, self._file_lock():
            self._append_entry(entry)
            entries = self._load_entries()
            self._write_state(entries, "forced" if force else "submit")
            self._log("forced" if force else "submit", entry, actor=actor,
                      note="force=True 强传" if force else "进入待审")
        return {"id": entry_id, "status": entry["status"], "allowed": bool(force),
                "entry": entry}

    # ---------------------------------------------------------------- 查询
    def list_pending(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 200))
        with self._lock:
            entries = [item for item in self._load_entries()
                       if str(item.get("status")) == "pending"]
        entries.sort(key=lambda item: str(item.get("created_at") or ""))
        return entries[:limit]

    def count_unreviewed(self, day: Any = None) -> int:
        target = _as_date(day, self.tz)
        with self._lock:
            entries = self._load_entries()
        return sum(1 for item in entries
                   if str(item.get("status")) == "pending"
                   and _entry_date(item, self.tz) == target)

    def get(self, entry_id: str) -> dict[str, Any] | None:
        wanted = str(entry_id or "").strip()
        if not wanted:
            return None
        with self._lock:
            for item in self._load_entries():
                if str(item.get("id")) == wanted:
                    return dict(item)
        return None

    def pending_bell(self, day: Any = None) -> str:
        """给值夜/睡前流程用的一行提示；没有待审返回空串。"""
        target = _as_date(day, self.tz)
        with self._lock:
            entries = self._load_entries()
        pending = [item for item in entries if str(item.get("status")) == "pending"]
        if not pending:
            return ""
        today = sum(1 for item in pending if _entry_date(item, self.tz) == target)
        return ("审阅闸门：共 %d 条待审（今日 %d 条），最早 %s；"
                "看 /longmem review，批 /longmem review ok <id>，驳 no <id>"
                % (len(pending), today, pending[0].get("id")))

    # ---------------------------------------------------------------- 审批
    async def approve(self, entry_id: str, actor: str = "",
                      apply: Callable[[Mapping[str, Any]], Any] | None = None) -> dict[str, Any]:
        """批准一条待审；有 apply 回调就执行真正的落库动作。

        返回 {"ok": True, "entry": ..., "result": ...} 或
             {"ok": False, "reason": ...}（不存在/状态不对/执行失败）。
        """
        wanted = str(entry_id or "").strip()
        with self._lock, self._file_lock():
            entries = self._load_entries()
            entry = next((item for item in entries if str(item.get("id")) == wanted), None)
            if entry is None:
                return {"ok": False, "reason": "not_found", "id": wanted}
            if str(entry.get("status")) != "pending":
                return {"ok": False, "reason": "status_%s" % entry.get("status"), "id": wanted}
            entry["status"] = "approving"
            entry["approving_at"] = self._now().isoformat(timespec="seconds")
            self._save_entries(entries)
            self._log("approve_start", entry, actor=actor)
        result: Any = None
        try:
            if apply is not None:
                result = apply(entry)
                if inspect.isawaitable(result):
                    result = await result
        except Exception as error:                     # 执行失败要留痕，不能悄悄吞
            with self._lock, self._file_lock():
                entries = self._load_entries()
                for item in entries:
                    if str(item.get("id")) == wanted:
                        item["status"] = "failed"
                        item["error"] = _clip(str(error), 300)
                        item["failed_at"] = self._now().isoformat(timespec="seconds")
                        entry = item
                        break
                self._save_entries(entries)
                self._write_state(entries, "approve_failed")
                self._log("approve_failed", entry, actor=actor, note=str(error))
            return {"ok": False, "reason": "apply_failed", "error": str(error),
                    "id": wanted, "entry": entry}
        with self._lock, self._file_lock():
            entries = self._load_entries()
            for item in entries:
                if str(item.get("id")) == wanted:
                    item["status"] = "approved"
                    item["approved_at"] = self._now().isoformat(timespec="seconds")
                    item["actor"] = str(actor or "")
                    item["result"] = result if isinstance(result, (str, int, float, bool, type(None), dict, list)) else str(result)
                    entry = item
                    break
            self._save_entries(entries)
            self._write_state(entries, "approve")
            self._log("approve", entry, actor=actor)
        return {"ok": True, "entry": dict(entry), "result": result}

    def reject(self, entry_id: str, actor: str = "", reason: str = "") -> dict[str, Any]:
        """驳回一条待审：只改状态、记日志，不执行任何落库。"""
        wanted = str(entry_id or "").strip()
        with self._lock, self._file_lock():
            entries = self._load_entries()
            entry = next((item for item in entries if str(item.get("id")) == wanted), None)
            if entry is None:
                return {"ok": False, "reason": "not_found", "id": wanted}
            if str(entry.get("status")) != "pending":
                return {"ok": False, "reason": "status_%s" % entry.get("status"), "id": wanted}
            entry["status"] = "rejected"
            entry["rejected_at"] = self._now().isoformat(timespec="seconds")
            entry["actor"] = str(actor or "")
            entry["reject_reason"] = _clip(reason, 200)
            self._save_entries(entries)
            self._write_state(entries, "reject")
            self._log("reject", entry, actor=actor, note=reason)
        return {"ok": True, "entry": dict(entry)}
