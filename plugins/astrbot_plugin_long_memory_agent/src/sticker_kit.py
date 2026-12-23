# -*- coding: utf-8 -*-
"""表情包知识库适配（dsh-nekowhale-stickers，2026-12-01）

只做三件事：
1. 拉 `nekowhale.json` 元数据（322 张，带情绪/场景词/用途/方向），本地缓存 6 小时；
2. 按情绪/场景词检索（复用 `src/stickers.py` 的零依赖加权打分）；
3. 选中的那张**按需下载** GIF，算 sha256 后写进现有表情库目录，再交给原有发送路径
   （所以去重、base64 回退、群白名单那些都不用改）。

素材许可 CC BY-NC 4.0：作者「可以叫我云大人（空间 space.bilibili.com/103739），kiriyuki.com 制作」。
代码 Apache-2.0。非商用可用，商用需单独授权；发图时不要抹掉署名。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.parse
import urllib.request

SITE = "https://kiriyuki.com"
META_PATH = "/meme/kit/nekowhale.json"
GIF_BASE = "/media/gif"
META_TTL_SECONDS = 6 * 3600
UA = "nekowhale-stickers (+https://kiriyuki.com)"
MAX_BYTES = 8 * 1024 * 1024


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class KitClient:
    """一个很小的知识库客户端：元数据 + 检索 + 按需落盘。"""

    def __init__(self, directory: str, logger=None, fetcher=None) -> None:
        self.dir = os.path.abspath(directory)
        self.logger = logger
        self._fetcher = fetcher          # 测试可注入 (url) -> bytes
        self.meta_path = os.path.join(self.dir, "nekowhale.json")
        self.cache_dir = os.path.join(self.dir, "byhash")
        os.makedirs(self.cache_dir, exist_ok=True)
        self._entries: list[dict] = []
        self._loaded = False

    # ── 工具 ──────────────────────────────────────────────
    def _log(self, msg: str, *args) -> None:
        try:
            if self.logger is not None:
                self.logger.info("表情库：" + msg, *args)
        except Exception:
            pass

    def _fetch(self, url: str) -> bytes:
        if self._fetcher is not None:
            return self._fetcher(url)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    # ── 元数据 ────────────────────────────────────────────
    def _meta_fresh(self) -> bool:
        try:
            return (time.time() - os.path.getmtime(self.meta_path)) < META_TTL_SECONDS
        except OSError:
            return False

    def load(self, *, force: bool = False) -> list[dict]:
        if self._loaded and not force:
            return self._entries
        if force or not self._meta_fresh():
            try:
                raw = self._fetch(SITE + META_PATH)
                data = json.loads(raw.decode("utf-8"))
                tmp = self.meta_path + ".tmp"
                with open(tmp, "wb") as fh:
                    fh.write(raw)
                os.replace(tmp, self.meta_path)
                self._log("元数据已更新（%d 字节）", len(raw))
            except Exception as error:
                self._log("元数据更新失败，用本地缓存（%s）", str(error)[:60])
        try:
            data = json.load(open(self.meta_path, encoding="utf-8"))
        except Exception:
            self._entries, self._loaded = [], True
            return self._entries
        entries = []
        for item in data.get("stickers") or []:
            if not isinstance(item, dict):
                continue
            ident = str(item.get("id") or "")
            pack, _, stem = ident.partition("/")
            entries.append({
                "id": ident,
                "pack": pack or "大肥鱼",
                "stem": stem,
                "hash": str(item.get("hash") or ""),
                "emotion": str(item.get("emotion") or ""),
                "tags": [str(t) for t in (item.get("tags") or [])],
                "use": str(item.get("use") or ""),
                "desc": str(item.get("desc") or ""),
                "dir": str(item.get("dir") or ""),
                "summary": ("%s｜%s" % (item.get("emotion") or "", item.get("use") or ""))[:120],
                "description": (" ".join([str(item.get("use") or "")]
                                         + [str(t) for t in (item.get("tags") or [])]
                                         + [str(item.get("desc") or "")]))[:300],
            })
        self._entries, self._loaded = entries, True
        return entries

    # ── 检索 ──────────────────────────────────────────────
    def pick(self, query: str, limit: int = 5) -> list[dict]:
        try:
            from .stickers import score_entry, terms
        except Exception:
            score_entry, terms = None, None
        entries = self.load()
        words = terms(query) if terms else [w for w in str(query or "").split() if w]
        scored: list[tuple[float, dict]] = []
        for entry in entries:
            if score_entry is not None:
                score = score_entry(entry, words)
            else:
                score = sum(2.0 for word in words if word in entry["description"])
            if not words or score > 0 or str(query).strip() in entry["emotion"]:
                scored.append((score, entry))
        scored.sort(key=lambda pair: -pair[0])
        out = []
        for score, entry in scored[:max(1, limit)]:
            out.append({"sticker_id": "kit:" + entry["hash"],
                        "summary": entry["summary"],
                        "description": entry["description"][:120],
                        "emotion": entry["emotion"],
                        "name": entry["stem"],
                        "usage": entry["use"],
                        "direction": entry["dir"],
                        "score": round(score, 3)})
        return out

    def find(self, ref: str) -> dict | None:
        ref = str(ref or "").strip()
        if not ref:
            return None
        ref_low = ref.lower()
        for entry in self.load():
            if ref_low in (entry["id"].lower(), entry["stem"].lower(),
                           entry["hash"].lower(), "kit:" + entry["hash"].lower()):
                return entry
        for entry in self.load():
            if ref == entry["emotion"] or ref in entry["tags"]:
                return entry
        return None

    # ── 按需落盘 ──────────────────────────────────────────
    def gif_url(self, entry: dict) -> str:
        return "%s%s/%s/%s%s" % (
            SITE, GIF_BASE,
            urllib.parse.quote(entry["pack"]),
            urllib.parse.quote(entry["stem"] + ".gif"),
            ("?h=" + entry["hash"]) if entry["hash"] else "")

    def ensure_gif(self, entry: dict) -> str | None:
        """下载并缓存；返回本地路径。同一张只下一次。"""
        cached = os.path.join(self.cache_dir, (entry["hash"] or _sha256(entry["id"].encode())) + ".gif")
        if os.path.exists(cached) and os.path.getsize(cached) > 0:
            return cached
        try:
            data = self._fetch(self.gif_url(entry))
        except Exception as error:
            self._log("下载失败 %s（%s）", entry["stem"], str(error)[:60])
            return None
        if not data or len(data) > MAX_BYTES:
            self._log("下载异常 %s（%d 字节）", entry["stem"], len(data or b""))
            return None
        tmp = cached + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, cached)
        return cached

    def materialize(self, ref: str, stickers) -> str | None:
        """把知识库里的某张接进现有表情库：算 sha256、复制进库存目录、补语义索引。

        返回 sha256（可直接当 sticker_id 用），失败返回 None。
        """
        entry = self.find(ref)
        if entry is None:
            return None
        path = self.ensure_gif(entry)
        if not path:
            return None
        try:
            data = open(path, "rb").read()
        except OSError:
            return None
        digest = _sha256(data)
        root = getattr(stickers, "root", None)
        if root is None:
            return None
        target = os.path.join(str(root), digest + ".gif")
        try:
            if not os.path.exists(target):
                tmp = target + ".tmp"
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, target)
        except OSError as error:
            self._log("写入库存失败（%s）", str(error)[:60])
            return None
        try:
            import asyncio
            coro = stickers.note(digest, summary=entry["summary"],
                                 description=entry["description"])
            try:
                asyncio.get_running_loop()
                asyncio.get_event_loop().create_task(coro)
            except RuntimeError:
                asyncio.run(coro)
        except Exception as error:
            self._log("补索引失败（%s）", str(error)[:60])
        return digest


def make(directory: str, logger=None) -> "KitClient":
    return KitClient(directory, logger)
