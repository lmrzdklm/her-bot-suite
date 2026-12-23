# -*- coding: utf-8 -*-
"""记忆写后回读复核（write-then-verify）：写完不算成功，下一轮回读注入块确认它真的进了上下文。

来源与取舍（2026-12-03）：借 bili-scroll `verify.mjs` 的「写完 → 下一轮回读 → 查不到就记没查到」
机制，落到长期记忆插件上：

- `note_write(scope, kind, item_id, title)`：每次产出摘要 / 写入记忆后登记一条 pending
  （`<插件>/data/memory_verify.jsonl`，一行一条）。
- `check_injected(scope, envelope)`：装配完成后读注入信封里的
  `summary_memory[].summary_id` / `memory_catalog[].memory_id`，命中 → `state=hit`；
  7 天内一直没命中 → `state=miss`。**只读比对，绝不改注入内容。**
- 文件最多 500 行，超了截断最旧的；所有异常吞掉，只打 `长程记忆：…` 日志。

开关：Lead 在 main.py 调一次 `configure(enabled=...)`。模块默认 enabled=True，
关掉时所有函数直接 no-op；文件不存在、目录不可写也不崩。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:  # 市场规范：日志器取自 astrbot.api；单测/独立导入时退化为标准库
    from astrbot.api import logger
except Exception:  # pragma: no cover - 只在脱离 AstrBot 的独立单测里发生
    import logging

    logger = logging.getLogger(__name__)

# 数据目录一律按模块位置算，别写死 /root（云端/本机路径不同）
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_FILE = _DATA_DIR / "memory_verify.jsonl"
MAX_LINES = 500                 # 滚动上限：最多保留 500 行
MISS_AFTER = timedelta(days=7)  # pending 满 7 天仍未命中才判 miss
_ENABLED = True
_LOCK = threading.Lock()


def configure(enabled: bool = True) -> None:
    """总开关（Lead 在 main.py 的 settings 赋值处调用一次）。默认开。"""
    global _ENABLED
    _ENABLED = bool(enabled)


def _now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def _parse_at(value: Any) -> datetime:
    """解析 at 字段；坏值当成「现在」，宁可不判 miss 也不误杀。"""
    try:
        text = str(value or "").strip()
        if text:
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    return datetime.now(timezone.utc)


def _read() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with _FILE.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(row, dict):
                    records.append(row)
    except FileNotFoundError:
        return []
    return records


def _save(records: list[dict[str, Any]]) -> None:
    """整文件重写（记录量 ≤500，代价可忽略）；超上限截断最旧的。"""
    records = records[-MAX_LINES:]
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FILE.with_name(_FILE.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for row in records:
                fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, _FILE)
    except Exception as error:
        try:
            logger.info("长程记忆：复核文件写入失败（%s）", str(error)[:120])
        except Exception:
            pass


def _as_id(value: Any) -> str:
    text = str(value or "").strip()
    return text


def _ids_in_items(items: Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(items, (list, tuple)):
        return ids
    for item in items:
        if isinstance(item, dict):
            for key in ("summary_id", "memory_id", "entry_id"):
                value = _as_id(item.get(key))
                if value:
                    ids.add(value)
    return ids


def note_write(scope_id: Any, kind: str, item_id: Any, title: str = "",
               *, now: datetime | None = None) -> None:
    """登记一条待复核（幂等：同 scope/kind/item_id 已有 pending 就不重复写）。"""
    if not _ENABLED:
        return
    try:
        scope = str(scope_id or "")
        ident = _as_id(item_id)
        if not scope or not ident:
            return
        kind = str(kind or "summary")
        stamp = _now(now).isoformat(timespec="seconds")
        with _LOCK:
            records = _read()
            for row in records:
                if (row.get("state") == "pending" and row.get("scope") == scope
                        and row.get("kind") == kind and row.get("item_id") == ident):
                    return
            records.append({
                "at": stamp,
                "scope": scope,
                "kind": kind,
                "item_id": ident,
                "title": str(title or "")[:120],
                "state": "pending",
            })
            _save(records)
    except Exception as error:
        try:
            logger.info("长程记忆：复核登记跳过（%s）", str(error)[:120])
        except Exception:
            pass


def check_injected(scope_id: Any, envelope: dict, *, now: datetime | None = None) -> None:
    """装配完后回读信封，把 pending 记录判成 hit / （满 7 天）miss。只读比对，不改注入。"""
    if not _ENABLED:
        return
    try:
        scope = str(scope_id or "")
        if not scope or not isinstance(envelope, dict):
            return
        stamp = _now(now)
        summary_ids = _ids_in_items(envelope.get("summary_memory"))
        catalog_ids = _ids_in_items(envelope.get("memory_catalog"))
        all_ids = summary_ids | catalog_ids
        changed = False
        hits: list[dict[str, Any]] = []
        misses: list[dict[str, Any]] = []
        with _LOCK:
            records = _read()
            for row in records:
                if row.get("state") != "pending" or str(row.get("scope") or "") != scope:
                    continue
                ident = _as_id(row.get("item_id"))
                kind = str(row.get("kind") or "summary")
                own_ids = catalog_ids if kind == "memory" else summary_ids
                hit = ident in own_ids or ident in all_ids
                if hit:
                    row["state"] = "hit"
                    row["checked_at"] = stamp.isoformat(timespec="seconds")
                    changed = True
                    hits.append(row)
                elif stamp - _parse_at(row.get("at")) >= MISS_AFTER:
                    row["state"] = "miss"
                    row["checked_at"] = stamp.isoformat(timespec="seconds")
                    changed = True
                    misses.append(row)
            if changed:
                _save(records)
        for row in hits:
            try:
                logger.info("长程记忆：记忆复核命中 scope=%s kind=%s id=%s title=%s",
                            str(row.get("scope"))[:8], row.get("kind"),
                            str(row.get("item_id"))[:12], str(row.get("title") or "")[:40])
            except Exception:
                pass
        for row in misses:
            try:
                logger.info("长程记忆：记忆复核未命中 scope=%s kind=%s id=%s title=%s",
                            str(row.get("scope"))[:8], row.get("kind"),
                            str(row.get("item_id"))[:12], str(row.get("title") or "")[:40])
            except Exception:
                pass
    except Exception as error:
        try:
            logger.info("长程记忆：记忆复核跳过（%s）", str(error)[:120])
        except Exception:
            pass
