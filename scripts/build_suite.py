#!/usr/bin/env python3
"""把 plugins/ 与 skills/ 构建成单个 AstrBot 插件 astrbot_plugin_her_suite。

产物：suite/astrbot_plugin_her_suite/
  main.py                宿主加载器（来自 src/main.py）
  _conf_schema.json      套件配置（来自 src/_conf_schema.json）
  metadata.yaml          套件元数据（来自 src/metadata.yaml）
  manifest.json          子插件清单
  requirements.txt       合并后的依赖
  vendored/<dir>/...     各子插件源码
  skills/<name>/...      随包技能
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PLUGINS = ROOT / "plugins"
SKILLS = ROOT / "skills"
SUITE_ROOT = ROOT / "suite"
SUITE_DIR = SUITE_ROOT / "astrbot_plugin_her_suite"
SUITE_PKG = "astrbot_plugin_her_suite"

# 个别插件在代码里写死了自己的顶层包名，合并后需指回 vendored 路径。
SELF_IMPORT_FIXES = {
    "astrbot_plugin_denia_share": ["astrbot_plugin_denia_share"],
    "astrbot_plugin_get_px": ["astrbot_plugin_get_px"],
    "astrbot_plugin_office_assistant": ["astrbot_plugin_office_assistant"],
    "meme_manager": ["meme_manager", "astrbot_plugin_meme_manager"],
}

# 只在特定运行环境才有意义的子插件，缺路径时宿主自动跳过。
REQUIRES = {
    "astrbot_plugin_xiaoman_op": ["/sdcard/Download/DSH-Go/xiaoman-op"],
}

# 任务分区（2026-12-24 主人要求）：每个子插件按它「主要干什么」归到唯一一个区，
# 写进 manifest，面板/文档/脚本都能按区看。跨区联动见 docs/PLUGIN_ZONES.md。
ZONES: dict[str, str] = {
    "astrbot_plugin_identity_guard": "identity",
    "astrbot_plugin_long_memory_agent": "memory",
    "astrbot_plugin_AstrNa": "social",
    "astrbot_plugin_pokepro": "social",
    "astrbot_plugin_denia_share": "social",
    "meme_manager": "social",
    "astrbot_plugin_memewiki": "social",
    "astrbot_plugin_bilibili_ai_bot": "content",
    "astrbot_plugin_browse_bridge": "content",
    "astrbot_plugin_listen_music": "content",
    "astrbot_plugin_matsuko_cover": "content",
    "astrbot_plugin_qzone_ultra": "content",
    "astrbot_plugin_get_px": "content",
    "astrbot_plugin_office_assistant": "office",
    "astrbot_plugin_auto_backup": "ops",
    "astrbot_plugin_cost_control": "ops",
    "astrbot_plugin_owner_config": "ops",
    "astrbot_plugin_xiaoman_op": "ops",
    "astrbot_plugin_home_bridge": "social",
}
ZONE_NAMES: dict[str, str] = {
    "identity": "身份与规则",
    "memory": "记忆与人格",
    "social": "群聊互动与社交",
    "content": "B站与内容",
    "office": "文档与办公",
    "ops": "运维与治理",
}

# 合并依赖时手工归一化的重复包（满足所有子插件的下界）。
REQUIREMENT_OVERRIDES = {
    "aiohttp": "aiohttp>=3.13.2,<4",
    "aiohttp-socks": "aiohttp-socks==0.12.0",
    "httpx": "httpx[socks]>=0.27,<1",
    "pillow": "Pillow>=10",
    "qrcode": "qrcode>=7.4",
    "yt-dlp": "yt-dlp>=2025.11.12",
}


def load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def copy_plugin(src: Path, dst: Path) -> None:
    ignored = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".github")
    shutil.copytree(src, dst, ignore=ignored)


def rewrite_self_imports(plugin_dir: Path, aliases: list[str]) -> int:
    """把 `from <自己的旧包名>...` 改写到 vendored 全路径。返回改动行数。"""
    if not aliases:
        return 0
    canonical = f"data.plugins.{SUITE_PKG}.vendored.{plugin_dir.name}"
    pat = re.compile(
        r"(?m)^(\s*(?:from|import)\s+)("
        + "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
        + r")(?=[.\s]|$)"
    )
    changed = 0
    for path in plugin_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        new_text, n = pat.subn(lambda m: m.group(1) + canonical, text)
        if n:
            path.write_text(new_text, encoding="utf-8")
            changed += n
    return changed


def merge_requirements(plugin_dirs: list[Path]) -> list[str]:
    entries: list[str] = []
    seen: set[str] = set()
    for p in plugin_dirs:
        req = p / "requirements.txt"
        if not req.exists():
            continue
        for raw_line in req.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            name = re.split(r"[=<>!~\[; ]", line, 1)[0].strip().lower()
            key = name
            if key in REQUIREMENT_OVERRIDES:
                line = REQUIREMENT_OVERRIDES[key]
            if key in seen:
                continue
            seen.add(key)
            entries.append(line)
    return entries


def build() -> None:
    if SUITE_ROOT.exists():
        shutil.rmtree(SUITE_ROOT)
    SUITE_DIR.mkdir(parents=True)
    (SUITE_DIR / "vendored").mkdir()
    (SUITE_DIR / "skills").mkdir()

    shutil.copy2(SRC / "main.py", SUITE_DIR / "main.py")
    for extra in sorted(SRC.glob("*.py")):
        if extra.name != "main.py":
            shutil.copy2(extra, SUITE_DIR / extra.name)
    shutil.copy2(SRC / "_conf_schema.json", SUITE_DIR / "_conf_schema.json")
    shutil.copy2(SRC / "metadata.yaml", SUITE_DIR / "metadata.yaml")
    (SUITE_DIR / "__init__.py").write_text("", encoding="utf-8")
    (SUITE_DIR / "vendored" / "__init__.py").write_text("", encoding="utf-8")

    plugin_dirs = sorted(
        d for d in PLUGINS.iterdir() if d.is_dir() and (d / "main.py").exists()
    )
    manifest_entries = []
    for src in plugin_dirs:
        dst = SUITE_DIR / "vendored" / src.name
        copy_plugin(src, dst)
        rewrites = rewrite_self_imports(dst, SELF_IMPORT_FIXES.get(src.name, []))
        meta = load_yaml(src / "metadata.yaml")
        entry = {
            "dir": src.name,
            "name": meta.get("name") or src.name,
            "version": str(meta.get("version") or ""),
            "author": meta.get("author"),
            "desc": meta.get("desc") if isinstance(meta.get("desc"), str) else "",
            "metadata": meta,
            "has_schema": (src / "_conf_schema.json").exists(),
            "requires": REQUIRES.get(src.name, []),
            "rewrites": rewrites,
            "zone": {
                "id": ZONES.get(src.name, "unzoned"),
                "name": ZONE_NAMES.get(ZONES.get(src.name, "unzoned"), "未分区"),
            },
        }
        manifest_entries.append(entry)
        print(
            f"vendored {src.name:38} v{entry['version']:10} "
            f"zone={entry['zone']['id']:8} schema={entry['has_schema']} rewrites={rewrites}"
        )

    (SUITE_DIR / "manifest.json").write_text(
        json.dumps({"suite": SUITE_PKG, "plugins": manifest_entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    reqs = merge_requirements(plugin_dirs)
    (SUITE_DIR / "requirements.txt").write_text("\n".join(reqs) + "\n", encoding="utf-8")

    if SKILLS.is_dir():
        for skill in sorted(SKILLS.iterdir()):
            if skill.is_dir():
                shutil.copytree(
                    skill,
                    SUITE_DIR / "skills" / skill.name,
                    ignore=shutil.ignore_patterns("__pycache__", ".git"),
                )
                print(f"bundled skill {skill.name}")

    total = sum(p.stat().st_size for p in SUITE_DIR.rglob("*") if p.is_file())
    print(f"\nbuilt {SUITE_DIR} ({total / 1024 / 1024:.1f} MB), {len(manifest_entries)} subplugins")
    print(f"requirements: {len(reqs)} entries")


if __name__ == "__main__":
    build()
