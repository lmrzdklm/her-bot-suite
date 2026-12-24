#!/usr/bin/env python3
"""把本地表情包迁移到 QQ 收藏，并清理低频旧表情（保底 min_keep 张）。

独立运行（只依赖 python3 标准库 + 同插件 src/sticker_qq.py，不依赖 AstrBot）：

  python3 sticker_qq_migrate.py --dry-run
  python3 sticker_qq_migrate.py --index-dir ~/.../stickers --max-upload 100 --min-keep 300

注意：
- 上传前把本地文件复制到宿主机 stage 目录，add_custom_face 传的是 NapCat 容器内路径；
- 上传/查回 md5 成功后写 index（qq_md5/qq_res_id/qq_url），再删本地文件与暂存副本；
- 任何上传失败（收藏上限/网络/查不到 md5）立即停止上传并保留剩余本地文件；
- 清理按 uses 从少到多、last_seen 从旧到新删除，绝不把总数降到 --min-keep 以下。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PLUGIN_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PLUGIN_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sticker_qq import (  # noqa: E402
    DEFAULT_MIN_KEEP,
    collect_items,
    existing_count,
    file_md5_upper,
    load_index,
    local_sticker_files,
    parse_favorite_details,
    plan_prune,
    save_index_atomic,
    upload_candidates,
)

DEFAULT_INDEX_DIR = "/home/ubuntu/AstrBot/data/plugin_data/astrbot_plugin_long_memory_agent/stickers"
DEFAULT_STAGE_DIR = "/home/ubuntu/napcat/astrbot_staging"
DEFAULT_NAPCAT_DIR = "/app/napcat/astrbot_staging"
DEFAULT_API = "http://127.0.0.1:3000"
DEFAULT_TOKEN = os.environ.get("NAPCAT_HTTP_TOKEN", "")


class NapCatError(RuntimeError):
    pass


def _call(api: str, token: str, action: str, body: dict[str, Any], timeout: float = 30.0) -> Any:
    url = api.rstrip("/") + "/" + action
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise NapCatError(f"{action} 请求失败：{str(error)[:160]}") from error
    if isinstance(payload, dict):
        status = payload.get("status")
        retcode = payload.get("retcode")
        if status in {"failed", "error"} or (isinstance(retcode, int) and retcode not in (0, 1)):
            message = payload.get("message") or payload.get("wording") or ""
            raise NapCatError(f"{action} 失败 retcode={retcode} {str(message)[:160]}")
    return payload


class NapCatClient:
    def __init__(self, api: str, token: str) -> None:
        self.api = api
        self.token = token

    def fetch_favorites(self) -> dict[str, dict[str, str]]:
        payload = _call(self.api, self.token, "fetch_custom_face_detail", {"count": 2000})
        return parse_favorite_details(payload)

    def add_custom_face(self, napcat_path: str) -> None:
        _call(self.api, self.token, "add_custom_face", {"file": napcat_path})

    def delete_custom_face(self, res_id: str) -> None:
        _call(self.api, self.token, "delete_custom_face", {"res_id": res_id})


def _print_counts(root: Path, index: dict[str, Any], files: dict[str, Path]) -> dict[str, int]:
    items = collect_items(index, files)
    qq_bound = sum(1 for item in items
                   if str(item["entry"].get("qq_md5") or "").strip())
    stats = {
        "index": len(index), "local": len(files), "existing": len(items),
        "qq_bound": qq_bound, "local_only": len(items) - qq_bound,
    }
    print(f"[sticker-qq] index={stats['index']} local={stats['local']} "
          f"existing={stats['existing']} qq_bound={stats['qq_bound']} "
          f"local_only={stats['local_only']}")
    return stats


def _dry_run(root: Path, index: dict[str, Any], files: dict[str, Path],
             min_keep: int, max_upload: int) -> int:
    _print_counts(root, index, files)
    uploads = upload_candidates(index, files)
    if max_upload > 0:
        uploads = uploads[:max_upload]
    prune = plan_prune(index, files, min_keep)
    print(f"[dry-run] 计划上传 {len(uploads)} 张（尚未绑定 QQ 收藏），按 uses 降序：")
    for item in uploads[:20]:
        entry = item["entry"]
        print(f"  upload {item['sticker_id'][:12]} uses={item['uses']} "
              f"last_seen={item['last_seen'] or '-'} file={item['path'].name}")
    if len(uploads) > 20:
        print(f"  ... 另有 {len(uploads) - 20} 张")
    remaining = existing_count(index, files) - len(prune)
    print(f"[dry-run] 计划清理 {len(prune)} 张（min_keep={min_keep}，清理后共 {remaining} 张）：")
    for item in prune[:20]:
        entry = item["entry"]
        print(f"  prune {item['sticker_id'][:12]} uses={item['uses']} "
              f"last_seen={item['last_seen'] or '-'} "
              f"qq_res_id={str(entry.get('qq_res_id') or '') or '-'}")
    if len(prune) > 20:
        print(f"  ... 另有 {len(prune) - 20} 张")
    print("[dry-run] 未修改任何文件，也未调用 NapCat。")
    return 0


def _upload_loop(root: Path, index: dict[str, dict[str, Any]], files: dict[str, Path],
                 client: NapCatClient, stage_dir: Path, napcat_dir: str,
                 max_upload: int) -> int:
    uploads = upload_candidates(index, files)
    if max_upload > 0:
        uploads = uploads[:max_upload]
    if not uploads:
        print("[upload] 没有待上传的本地表情。")
        return 0
    try:
        favorites = client.fetch_favorites()
    except Exception as error:  # pragma: no cover - 仅真实网络失败走这里
        print(f"[upload] 读取 QQ 收藏失败，停止上传并保留本地：{error}")
        return 1
    stage_dir.mkdir(parents=True, exist_ok=True)
    success = 0
    for item in uploads:
        sid = item["sticker_id"]
        path = item["path"]
        entry = dict(index.get(sid) or item["entry"])
        try:
            md5 = file_md5_upper(path)
            detail = favorites.get(md5)
            if detail is None:
                staged = stage_dir / path.name
                shutil.copy2(path, staged)
                try:
                    client.add_custom_face(
                        napcat_dir.rstrip("/") + "/" + path.name)
                    favorites = client.fetch_favorites()
                    detail = favorites.get(md5)
                finally:
                    try:
                        staged.unlink()
                    except FileNotFoundError:
                        pass
                if detail is None:
                    raise NapCatError("上传后未在 fetch_custom_face_detail 找到对应 md5")
            entry["qq_md5"] = md5
            entry["qq_res_id"] = detail.get("res_id") or ""
            entry["qq_url"] = detail.get("url") or ""
            index[sid] = entry
            save_index_atomic(root, index)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            success += 1
            print(f"[upload] ok {sid[:12]} uses={item['uses']} -> md5={md5} "
                  f"(已删本地，剩余 {len(uploads) - success} 张)")
        except Exception as error:
            print(f"[upload] 失败 {sid[:12]}：{str(error)[:160]}")
            print("[upload] 已停止后续上传，本地文件保留。")
            return success
    print(f"[upload] 完成：成功 {success} 张。")
    return success


def _prune(root: Path, index: dict[str, dict[str, Any]], files: dict[str, Path],
           client: NapCatClient, min_keep: int) -> int:
    victims = plan_prune(index, files, min_keep)
    if not victims:
        print(f"[prune] 现存 {existing_count(index, files)} 张，无需清理（min_keep={min_keep}）。")
        return 0
    removed = 0
    for item in victims:
        sid = item["sticker_id"]
        entry = index.get(sid) or item["entry"]
        res_id = str(entry.get("qq_res_id") or "").strip()
        if res_id:
            try:
                client.delete_custom_face(res_id)
            except Exception as error:
                print(f"[prune] 删除 QQ 收藏失败 {sid[:12]}：{str(error)[:120]}")
        path = item["path"]
        if path is not None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        index.pop(sid, None)
        save_index_atomic(root, index)
        removed += 1
        print(f"[prune] removed {sid[:12]} uses={item['uses']} "
              f"last_seen={item['last_seen'] or '-'} qq_res_id={res_id or '-'}")
    print(f"[prune] 清理 {removed} 张，剩余 {existing_count(index, local_sticker_files(root))} 张。")
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="表情包迁移到 QQ 收藏并清理低频旧表情")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不修改任何文件/收藏")
    parser.add_argument("--max-upload", type=int, default=0, help="最多上传几张；0=不限制")
    parser.add_argument("--min-keep", type=int, default=DEFAULT_MIN_KEEP,
                        help=f"清理后至少保留的总数（默认 {DEFAULT_MIN_KEEP}）")
    parser.add_argument("--index-dir", default=DEFAULT_INDEX_DIR, help="stickers 目录（含 index.json）")
    parser.add_argument("--stage-dir", default=DEFAULT_STAGE_DIR, help="宿主机暂存目录")
    parser.add_argument("--napcat-dir", default=DEFAULT_NAPCAT_DIR, help="NapCat 容器内的暂存目录")
    parser.add_argument("--api", default=DEFAULT_API, help="NapCat OneBot HTTP 地址")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="NapCat HTTP Authorization token")
    args = parser.parse_args(argv)
    if args.min_keep < 0:
        parser.error("--min-keep 不能为负数")
    if args.max_upload < 0:
        parser.error("--max-upload 不能为负数")
    root = Path(args.index_dir).expanduser()
    if not root.exists():
        print(f"[sticker-qq] 目录不存在：{root}")
        return 2
    index = load_index(root)
    files = local_sticker_files(root)
    if args.dry_run:
        return _dry_run(root, index, files, args.min_keep, args.max_upload)
    client = NapCatClient(args.api, args.token)
    _upload_loop(root, index, files, client,
                 Path(args.stage_dir).expanduser(), args.napcat_dir, args.max_upload)
    # 上传过程可能删了本地文件/改了 index，重新读一次再清理
    index = load_index(root)
    files = local_sticker_files(root)
    _prune(root, index, files, client, args.min_keep)
    _print_counts(root, load_index(root), local_sticker_files(root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
