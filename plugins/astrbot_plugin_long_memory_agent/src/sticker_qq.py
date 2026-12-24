"""QQ 收藏表情相关纯函数（不依赖 AstrBot 运行时，便于单测与脚本复用）。

2026-12-24：表情包本地占 638MB，改存 QQ 收藏（QQ 服务器）：
- index.json 每条可带 qq_md5 / qq_res_id / qq_url；
- 发送优先走 NapCat 的 send_custom_face，失败再回退本地文件；
- 迁移脚本按 uses/last_seen 排序做「上传并删本地」，清理时保底 min_keep 张。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

# 与 stickers.py 保持一致的扩展名→MIME 映射（这里不 import stickers，避免拉起 astrbot）
MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}

DEFAULT_MIN_KEEP = 300


# ---------------------------------------------------------------- 发送助手
def _as_int(value: Any) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


async def send_sticker_record(
    record: Any,
    *,
    gateway: Any = None,
    qq_enabled: bool = False,
    group_id: str = "",
    user_id: str = "",
    send_local: Callable[[], Awaitable[Any]] | None = None,
    note_use: Callable[[], Awaitable[Any]] | None = None,
    log: Callable[[str], None] | None = None,
) -> bool:
    """统一发送一张表情：有 QQ 收藏先发 send_custom_face，失败回退本地文件。

    返回 True 表示已发出（成功时调用 note_use）。既无 QQ 收藏又无本地文件
    （send_local 为 None）时静默返回 False，不抛异常。
    """
    md5 = str(getattr(record, "qq_md5", "") or "").strip().upper()
    gid, uid = _as_int(group_id), _as_int(user_id)
    if qq_enabled and md5 and gateway is not None and (gid is not None or uid is not None):
        params: dict[str, Any] = {"emoji_id": md5}
        if gid is not None:
            params["group_id"] = gid
        else:
            params["user_id"] = uid
        try:
            await gateway.execute("send_custom_face", **params)
        except Exception as error:  # 收藏被删/网络/配额失败 → 回退本地
            if log is not None:
                log(f"QQ 收藏表情发送失败，回退本地：{str(error)[:120]}")
        else:
            if note_use is not None:
                await note_use()
            return True
    if send_local is not None:
        try:
            await send_local()
        except Exception as error:
            if log is not None:
                log(f"本地表情发送失败：{str(error)[:120]}")
            return False
        if note_use is not None:
            await note_use()
        return True
    return False


# ------------------------------------------------------------ 索引/迁移纯函数
def load_index(root: str | os.PathLike[str]) -> dict[str, dict[str, Any]]:
    """读 stickers/index.json；坏文件/不存在返回空 dict。"""
    try:
        raw = json.loads((Path(root) / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def save_index_atomic(root: str | os.PathLike[str], index: Mapping[str, Any]) -> None:
    """tmp + os.replace，避免运行中的进程读到半截 JSON。"""
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    destination = root_path / "index.json"
    fd, temporary = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=root_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(index, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def local_sticker_files(root: str | os.PathLike[str]) -> dict[str, Path]:
    """本地表情文件（不含 index.json / 隐藏文件 / 符号链接），按 sha 小写建索引。"""
    root_path = Path(root)
    if not root_path.exists():
        return {}
    files: dict[str, Path] = {}
    for item in root_path.iterdir():
        if (item.is_file() and not item.is_symlink()
                and not item.name.startswith(".") and item.name != "index.json"):
            files[item.stem.lower()] = item
    return files


def _entry_uses(entry: Mapping[str, Any]) -> int:
    try:
        return int(entry.get("uses", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _entry_seen_timestamp(entry: Mapping[str, Any], path: Path | None) -> float:
    raw = str(entry.get("last_seen") or "").strip()
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
            return parsed.timestamp()
        except ValueError:
            pass
    if path is not None:
        try:
            return path.stat().st_mtime
        except OSError:
            pass
    return 0.0


def _make_item(sticker_id: str, entry: Mapping[str, Any], path: Path | None) -> dict[str, Any]:
    return {
        "sticker_id": sticker_id,
        "entry": dict(entry),
        "path": path,
        "has_local": path is not None,
        "uses": _entry_uses(entry),
        "last_seen": str(entry.get("last_seen") or ""),
        "seen_ts": _entry_seen_timestamp(entry, path),
    }


def collect_items(index: Mapping[str, Mapping[str, Any]],
                  files: Mapping[str, Path]) -> list[dict[str, Any]]:
    """以 index 为主、本地文件兜底的现存表情清单（本地已删但 qq_md5 仍在 = 存在）。"""
    lowered = {str(k).lower(): (str(k), v) for k, v in index.items()}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for digest, path in sorted(files.items()):
        original, entry = lowered.get(digest, (digest, {}))
        items.append(_make_item(digest, entry, path))
        seen.add(digest)
    for digest, (original, entry) in sorted(lowered.items()):
        if digest in seen:
            continue
        if str(entry.get("qq_md5") or "").strip():
            items.append(_make_item(digest, entry, None))
    return items


def existing_count(index: Mapping[str, Mapping[str, Any]],
                   files: Mapping[str, Path]) -> int:
    return len(collect_items(index, files))


def upload_candidates(index: Mapping[str, Mapping[str, Any]],
                      files: Mapping[str, Path]) -> list[dict[str, Any]]:
    """还没绑定 QQ 收藏的本地表情，按 uses 从高到低、last_seen 新到旧排序。"""
    lowered = {str(k).lower(): v for k, v in index.items()}
    candidates: list[dict[str, Any]] = []
    for digest, path in files.items():
        entry = lowered.get(digest) or {}
        if str(entry.get("qq_md5") or "").strip():
            continue  # 已迁移：本地文件是迁移残留，不应再上传
        candidates.append(_make_item(digest, entry, path))
    candidates.sort(key=lambda item: (-item["uses"], -item["seen_ts"], item["sticker_id"]))
    return candidates


def plan_prune(index: Mapping[str, Mapping[str, Any]],
               files: Mapping[str, Path], min_keep: int) -> list[dict[str, Any]]:
    """要清理的条目：uses 最少且最久没用，且清理后总数绝不小于 min_keep。"""
    items = collect_items(index, files)
    floor = max(0, int(min_keep))
    if len(items) <= floor:
        return []
    remove = len(items) - floor
    ordered = sorted(items, key=lambda item: (item["uses"], item["seen_ts"], item["sticker_id"]))
    return ordered[:remove]


def file_md5_upper(path: str | os.PathLike[str]) -> str:
    digest = hashlib.md5()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def parse_favorite_details(payload: Any) -> dict[str, dict[str, str]]:
    """把 fetch_custom_face_detail 的返回归一成 {大写md5: {res_id, url}}。"""
    data: Any = payload
    if isinstance(payload, Mapping):
        data = payload.get("data", payload)
    result: dict[str, dict[str, str]] = {}
    if not isinstance(data, list):
        return result
    for item in data:
        if not isinstance(item, Mapping):
            continue
        md5 = str(item.get("md5") or "").strip().upper()
        if not md5:
            continue
        result[md5] = {
            "res_id": str(item.get("resId") or item.get("res_id") or ""),
            "url": str(item.get("url") or ""),
        }
    return result


def media_type_for(path: Path | None, entry: Mapping[str, Any] | None = None) -> str:
    entry = entry or {}
    declared = str(entry.get("media_type") or "").strip()
    if declared:
        return declared
    if path is not None:
        ext = path.suffix.lower().lstrip(".")
        if ext in MEDIA_TYPES:
            return MEDIA_TYPES[ext]
    return "application/octet-stream"

