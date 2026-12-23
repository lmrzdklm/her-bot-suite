#!/usr/bin/env python3
"""从 AstrBot 实例卸载套件并恢复旧插件目录。

用法：
    python uninstall_suite.py --root /home/ubuntu/AstrBot
    python uninstall_suite.py --root ... --backup <data/plugin_backups/her-suite-...>
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

SUITE_DIRNAME = "astrbot_plugin_her_suite"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path.cwd()))
    ap.add_argument("--backup", default="", help="指定要恢复的备份目录（默认取最新）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    plugins_dir = root / "data" / "plugins"
    backups_root = root / "data" / "plugin_backups"

    if args.backup:
        backup = Path(args.backup).resolve()
    else:
        candidates = sorted(backups_root.glob("her-suite-*")) if backups_root.is_dir() else []
        if not candidates:
            print(f"没有找到备份目录（{backups_root}/her-suite-*）", file=sys.stderr)
            return 2
        backup = candidates[-1]
    if not backup.is_dir():
        print(f"备份目录不存在：{backup}", file=sys.stderr)
        return 2

    dirs = [p for p in backup.iterdir() if p.is_dir()]
    print(json.dumps({"root": str(root), "backup": str(backup), "restore": [p.name for p in dirs], "dry_run": args.dry_run}, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0

    target = plugins_dir / SUITE_DIRNAME
    if target.exists():
        parking = root / "data" / "plugin_backups" / f"her-suite-uninstalled-{time.strftime('%Y%m%d_%H%M%S')}"
        parking.mkdir(parents=True, exist_ok=True)
        shutil.move(str(target), str(parking / SUITE_DIRNAME))
        print(f"套件已移出到 {parking}")

    for d in dirs:
        if d.name == SUITE_DIRNAME:
            continue
        dest = plugins_dir / d.name
        if dest.exists():
            print(f"跳过已存在的 {dest}")
            continue
        shutil.copytree(d, dest)
        print(f"已恢复旧插件：{d.name}")
    print("完成。重启 AstrBot 生效。套件配置 data/config/astrbot_plugin_her_suite_config.json 保留未删。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
