# -*- coding: utf-8 -*-
"""自我认知层（借 qq-dsh-bridge selfNote 第四层记忆的思路，纯逻辑 + 轻量文件 IO）。

来历：长程记忆有事件/摘要/画像三层，但「它对自己的叙述」没有单独落点。
本模块把 selfNote 搬过来：独立 JSONL 存储（默认上限 40 条）、同句去重只刷新
时间、渲染时只取最新 N 条并封顶字数，避免每次对话都往上下文里塞一整坨。

设计约定：
- 纯标准库（json/os/re/tempfile/datetime/...），不 import 插件内其它模块；
- 所有公开函数对坏输入（None / 垃圾 dict / 坏路径 / 坏时间）都不抛异常；
- 写文件用「同目录临时文件 + os.replace」原子替换，异常吞掉返回 ok=False，
  调用方（main.py）不应因自我叙述写失败而崩；
- `at` 一律存 ISO 本地时间字符串（naive，如 2026-12-02T23:50:00）。
"""
from __future__ import annotations

import datetime
import json
import math
import os
import re
import tempfile
import time

# 默认值：存储上限 / 渲染条数 / 渲染字数 / 单句上限 / 单次抽取上限 / 会话间隔
DEFAULT_MAX_ITEMS = 40
DEFAULT_RENDER_ITEMS = 8
DEFAULT_RENDER_CHARS = 400
MAX_TEXT_CHARS = 200
MAX_PARSE_ITEMS = 5
DEFAULT_GAP_SECONDS = 10800

# 模型输出里的自我叙述标记：[selfnote] / SELFNOTE: / 【自述】
_MARK_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?(?:\[selfnote\]|selfnote|【自述】)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)

# 控制字符（保留可见字符；\t\n\r 先当空白处理）
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _to_int(value, default: int) -> int:
    """把任意输入安全转成 int（坏输入 / bool 用 default）。"""
    if isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _local_iso(ts: float) -> str:
    """把 epoch 秒转成本地 naive ISO 字符串（秒精度）。"""
    try:
        return datetime.datetime.fromtimestamp(float(ts)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _now_iso() -> str:
    """当前本地时间 ISO 字符串（秒精度）。"""
    return datetime.datetime.now().isoformat(timespec="seconds")


def _to_epoch(value):
    """把 epoch 数字 / ISO 字符串 / 数字字符串转成 epoch 秒；不认识 → None。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        pass
    else:
        return number if math.isfinite(number) else None
    try:
        moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    try:
        return moment.timestamp()
    except (OSError, OverflowError, ValueError):
        return None


def normalize(text) -> str:
    """规整一句自我叙述：去控制字符、压空白、strip、截断到 200 字；空返回 ""。

    支持 str 与 int/float（转文字）；其它类型（None/容器/bool）一律 ""。
    """
    if isinstance(text, str):
        raw = text
    elif isinstance(text, bool):
        return ""
    elif isinstance(text, (int, float)):
        raw = str(text)
    else:
        return ""
    cleaned = _CTRL_RE.sub("", raw)
    # \t / \n / \r 与全角空格一并压成单个半角空格
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:MAX_TEXT_CHARS]


def _note_ts(note) -> float:
    """取一条 note 的时间戳（坏值给 -inf，淘汰时先出、渲染时排最后）。"""
    if isinstance(note, dict):
        epoch = _to_epoch(note.get("at"))
    else:
        epoch = None
    return epoch if epoch is not None else float("-inf")


def _sorted_notes(notes):
    """把 note 列表按时间升序稳定排序（坏 at 最少，保持原相对顺序）。"""
    return sorted(notes, key=_note_ts)


def load(path) -> list[dict]:
    """容错读 JSONL：坏行跳过、非 dict 跳过、空句跳过；文件不存在 / 坏路径 → []。

    返回 [{"text": str, "at": str, "source": str}, ...]，保持文件行序。
    """
    if not isinstance(path, (str, bytes, os.PathLike)):
        return []
    notes: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(item, dict):
                    continue
                text = normalize(item.get("text"))
                if not text:
                    continue
                at = item.get("at")
                at = at.strip() if isinstance(at, str) else ""
                source = item.get("source")
                source = source.strip() if isinstance(source, str) else ""
                notes.append({"text": text, "at": at,
                              "source": source or "reflection"})
    except (OSError, ValueError):
        return []
    return notes


def _atomic_write(path, notes) -> None:
    """把 notes 写回 JSONL：同目录临时文件 + os.replace 原子替换。"""
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    payload = "".join(
        json.dumps(note, ensure_ascii=False) + "\n" for note in notes
    )
    fd, temp_path = tempfile.mkstemp(prefix=".selfnote-", suffix=".tmp",
                                     dir=directory or None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def add(path, text, *, now_iso=None, source="reflection",
        max_items=DEFAULT_MAX_ITEMS) -> dict:
    """新增 / 刷新一条自我叙述，返回状态 dict（不抛异常）。

    - 归一化后为空 → {"ok": False, "reason": "empty", "added": False,
      "updated": False, "count": N}；
    - 同句（normalize 后完全相同）已存在 → 只刷新 at/source，updated=True；
    - 否则追加；超过 max_items 按 at 最旧淘汰，保留最新 max_items 条；
    - 写盘异常 → {"ok": False, "reason": "io_error", ...}，调用方不应崩。
    """
    limit = _to_int(max_items, DEFAULT_MAX_ITEMS)
    if limit < 1:
        limit = 1
    notes = load(path)
    count = len(notes)
    normalized = normalize(text)
    if not normalized:
        return {"ok": False, "reason": "empty", "added": False,
                "updated": False, "count": count}
    at = now_iso.strip() if isinstance(now_iso, str) else ""
    if not at:
        at = _now_iso()
    src = source.strip() if isinstance(source, str) else ""
    src = src or "reflection"
    added = False
    updated = False
    replaced = False
    for note in notes:
        if note.get("text") == normalized:
            note["at"] = at
            note["source"] = src
            updated = True
            replaced = True
            break
    if not replaced:
        notes.append({"text": normalized, "at": at, "source": src})
        added = True
    notes = _sorted_notes(notes)
    if len(notes) > limit:
        notes = notes[-limit:]
    try:
        _atomic_write(path, notes)
    except (OSError, ValueError, TypeError):
        return {"ok": False, "reason": "io_error", "added": False,
                "updated": False, "count": len(notes)}
    return {"ok": True, "added": added, "updated": updated,
            "count": len(notes)}


def render(notes, *, max_items=DEFAULT_RENDER_ITEMS,
           max_chars=DEFAULT_RENDER_CHARS) -> str:
    """渲染给上下文的最新自我叙述：最新 N 条、按时间倒序、一行一条，总字数封顶。

    坏输入 / 空列表 / max_chars <= 0 → ""；总长度不超过 max_chars。
    """
    item_limit = _to_int(max_items, DEFAULT_RENDER_ITEMS)
    if item_limit < 0:
        item_limit = 0
    char_limit = _to_int(max_chars, DEFAULT_RENDER_CHARS)
    if char_limit <= 0 or item_limit == 0 or not isinstance(notes, (list, tuple)):
        return ""
    candidates = []
    for note in notes:
        if isinstance(note, dict):
            text = normalize(note.get("text"))
            epoch = _note_ts(note)
        elif isinstance(note, str):
            text = normalize(note)
            epoch = float("-inf")
        else:
            continue
        if text:
            candidates.append((epoch, text))
    if not candidates:
        return ""
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    lines = ["- " + text for _, text in candidates[:item_limit]]
    kept: list[str] = []
    used = 0
    for line in lines:
        extra = len(line) + (1 if kept else 0)
        if used + extra <= char_limit:
            kept.append(line)
            used += extra
    if not kept:
        # 第一条就超封顶：硬截断到 max_chars，保证「有内容且不超限」
        return lines[0][:char_limit]
    return "\n".join(kept)


def parse(raw_text) -> list[str]:
    """从模型输出里抽自我叙述行，支持 [selfnote] / SELFNOTE: / 【自述】三种标记。

    大小写不敏感、兼容全角冒号；每句 normalize 后非空才收，最多 5 条。
    无标记 / 坏输入 → []。
    """
    if not isinstance(raw_text, str):
        return []
    found: list[str] = []
    for line in raw_text.splitlines():
        match = _MARK_RE.match(line)
        if not match:
            continue
        text = normalize(match.group(1))
        if not text:
            continue
        found.append(text)
        if len(found) >= MAX_PARSE_ITEMS:
            break
    return found


def should_inject(last_active_ts, now_ts, gap_seconds=DEFAULT_GAP_SECONDS) -> bool:
    """会话边界判定：上次活动距今 ≥ gap_seconds 视为新会话 → True。

    - 上次活动未知（None / 坏值 / 从未活动）→ True（新会话，该注入）；
    - now 坏值 → 退回当前时间；gap 坏值 → 退回默认 10800 秒；
    - 时钟回拨（now < last）→ False（不当作新会话）。
    """
    gap = _to_epoch(gap_seconds)
    if gap is None or gap < 0:
        gap = float(DEFAULT_GAP_SECONDS)
    last = _to_epoch(last_active_ts)
    if last is None:
        return True
    now = _to_epoch(now_ts)
    if now is None:
        now = time.time()
    return (now - last) >= gap
