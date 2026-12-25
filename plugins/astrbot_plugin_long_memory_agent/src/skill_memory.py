# -*- coding: utf-8 -*-
"""技能经验层 `.memory.md` + 30 天过期只列清单（2026-12-26 借 12 MUSE-Autoskill / 自我进化 v2.3）。

- 每个技能目录旁挂一个 `.memory.md`，记录用这个技能踩过的坑/成功经验（只追加，带日期）；
- 技能目录文件 30 天没改过 → 列进过期清单，**只列不删**，等主人确认；
- 纯函数，读写都用传入目录，不碰线上文件。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

MEMORY_NAME = ".memory.md"
EXPIRE_DAYS = 30


def memory_path(skill_dir: Any) -> Path:
    return Path(str(skill_dir)) / MEMORY_NAME


def append_memory(skill_dir: Any, text: Any, date_text: str = "") -> Path:
    """追加一条经验（日期前缀）；空文本不写。"""
    body = " ".join(str(text or "").split())
    if not body:
        return memory_path(skill_dir)
    path = memory_path(skill_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = (str(date_text) if date_text else time.strftime("%Y-%m-%d"))
    line = "- %s %s\n" % (prefix, body[:500])
    if path.exists():
        old = path.read_text(encoding="utf-8")
    else:
        old = "# 技能经验\n"
    if line in old:
        return path
    path.write_text(old.rstrip("\n") + "\n" + line, encoding="utf-8")
    return path


def read_memory(skill_dir: Any) -> str:
    path = memory_path(skill_dir)
    try:
        return path.read_text(encoding="utf-8") if path.exists() else ""
    except Exception:
        return ""


def expire_list(root: Any, days: int = EXPIRE_DAYS, now: float | None = None) -> list[dict]:
    """列出 root 下超过 days 天没改动的技能目录（只列，不删）。"""
    root_path = Path(str(root))
    if not root_path.is_dir():
        return []
    ref = time.time() if now is None else float(now)
    cutoff = ref - max(1, int(days)) * 86400
    stale: list[dict] = []
    try:
        for child in sorted(root_path.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            latest = 0.0
            for dirpath, _dirnames, filenames in os.walk(child):
                for name in filenames:
                    try:
                        latest = max(latest, os.path.getmtime(os.path.join(dirpath, name)))
                    except OSError:
                        continue
            if latest and latest < cutoff:
                stale.append({"name": child.name,
                              "age_days": int((ref - latest) // 86400),
                              "path": str(child)})
    except Exception:
        return stale
    return stale
