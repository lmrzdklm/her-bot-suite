#!/usr/bin/env python3
"""把一个 AstrBot 实例的多个插件迁移成单一套件 astrbot_plugin_her_suite。

用法（在 AstrBot 机器上执行）：
    python install_suite.py --root /home/ubuntu/AstrBot --suite-dir <本仓库>/suite/astrbot_plugin_her_suite
    python install_suite.py --root /home/ubuntu/AstrBot --suite-dir ... --dry-run
    python install_suite.py --root ... --suite-dir ... --install-deps

做的事：
1. 读旧插件启用状态（data_v4.db 的 inactivated_plugins 与已安装目录），算出哪些保留启用；
2. 把旧插件目录移到 data/plugin_backups/her-suite-<时间>/（不在 data/plugins 下，不会双载）；
3. 复制套件到 data/plugins/astrbot_plugin_her_suite；
4. 写 data/config/astrbot_plugin_her_suite_config.json 的 disabled_plugins；
5. 把套件自带技能补到 data/skills（不覆盖已有）；
6. 可选安装合并后的 requirements（默认不动 pip）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SUITE_DIRNAME = "astrbot_plugin_her_suite"


def load_manifest(suite_dir: Path) -> list[dict]:
    data = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    return data["plugins"] if isinstance(data, dict) else data


def read_inactivated(root: Path) -> set[str]:
    db = root / "data" / "data_v4.db"
    if db.exists():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            row = con.execute(
                "select value from preferences where scope='global' and key='inactivated_plugins'"
            ).fetchone()
            con.close()
            if row:
                val = json.loads(row[0])
                if isinstance(val, dict):
                    val = val.get("val", [])
                return {str(x) for x in (val or [])}
        except Exception as exc:
            print(f"! 读取 inactivated_plugins 失败，按全部启用处理：{exc}", file=sys.stderr)
    prefs = root / "data" / "shared_preferences.json"
    if prefs.exists():
        try:
            data = json.loads(prefs.read_text(encoding="utf-8-sig"))
            val = data.get("inactivated_plugins", [])
            if isinstance(val, dict):
                val = val.get("val", [])
            return {str(x) for x in (val or [])}
        except Exception:
            pass
    return set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("ASTRBOT_ROOT") or os.getcwd())
    ap.add_argument("--suite-dir", default=str(Path(__file__).resolve().parent.parent / "suite" / SUITE_DIRNAME))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--install-deps", action="store_true")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--force-all-enabled", action="store_true", help="忽略旧启用状态，套件内全部启用")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    suite_dir = Path(args.suite_dir).resolve()
    plugins_dir = root / "data" / "plugins"
    config_dir = root / "data" / "config"
    skills_dir = root / "data" / "skills"
    if not plugins_dir.is_dir():
        print(f"找不到 {plugins_dir}，--root 指错了吗？", file=sys.stderr)
        return 2
    if not (suite_dir / "manifest.json").exists() or not (suite_dir / "main.py").exists():
        print(f"{suite_dir} 不是构建好的套件目录", file=sys.stderr)
        return 2

    manifest = load_manifest(suite_dir)
    dirs = [e["dir"] for e in manifest]
    inactivated = read_inactivated(root)
    old_dirs = [d for d in dirs if (plugins_dir / d).is_dir()]

    if not old_dirs or args.force_all_enabled:
        # 全新机器（没装过旧插件）或显式要求：整套件全部启用
        enabled = list(dirs)
    else:
        enabled = []
        for d in old_dirs:
            module_path = f"data.plugins.{d}.main"
            if module_path not in inactivated:
                enabled.append(d)
    disabled = [d for d in dirs if d not in enabled]

    print(json.dumps({
        "root": str(root),
        "old_plugin_dirs": old_dirs,
        "enabled": enabled,
        "disabled": disabled,
        "inactivated_in_db": sorted(inactivated),
        "dry_run": args.dry_run,
    }, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0

    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup_root = root / "data" / "plugin_backups" / f"her-suite-{stamp}"
    backup_root.mkdir(parents=True, exist_ok=True)

    # 已在位的旧套件也先备份，避免覆盖
    target_plugin = plugins_dir / SUITE_DIRNAME
    if target_plugin.exists():
        shutil.move(str(target_plugin), str(backup_root / SUITE_DIRNAME))

    for d in old_dirs:
        shutil.move(str(plugins_dir / d), str(backup_root / d))
    print(f"已备份旧插件目录到 {backup_root}")

    shutil.copytree(suite_dir, target_plugin)
    print(f"已安装套件 -> {target_plugin}")

    config_dir.mkdir(parents=True, exist_ok=True)
    suite_cfg_path = config_dir / f"{SUITE_DIRNAME}_config.json"
    cfg = {}
    if suite_cfg_path.exists():
        try:
            cfg = json.loads(suite_cfg_path.read_text(encoding="utf-8-sig"))
        except Exception:
            cfg = {}
    cfg.setdefault("install_skills", True)
    cfg["disabled_plugins"] = disabled
    suite_cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    print(f"已写套件配置 -> {suite_cfg_path}（禁用 {len(disabled)} 个）")

    if (suite_dir / "skills").is_dir():
        skills_dir.mkdir(parents=True, exist_ok=True)
        for skill in sorted((suite_dir / "skills").iterdir()):
            if not skill.is_dir():
                continue
            target = skills_dir / skill.name
            if target.exists():
                print(f"技能已存在，跳过：{skill.name}")
                continue
            shutil.copytree(skill, target)
            print(f"已复制技能：{skill.name}")

    if args.install_deps:
        req = suite_dir / "requirements.txt"
        if req.exists():
            print("安装合并依赖…")
            subprocess.check_call([args.python, "-m", "pip", "install", "-r", str(req)])
        else:
            print("套件没有 requirements.txt，跳过依赖安装")

    print("完成。重启 AstrBot 后查看日志中 [her-suite] 的加载行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
