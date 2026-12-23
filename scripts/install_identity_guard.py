#!/usr/bin/env python3
"""把核心人格规则从长程记忆的 prompt_injections 迁进 identity_guard 的封存档案。

用法：
  python3 install_identity_guard.py --root <AstrBot 根> [--names n1,n2] [--bot 名称]
不传 --names 时按核心规则名自动挑选当前启用的那些。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

CORE_CANDIDATES = [
    "拟人·人设与语言铁律（改这里调性格/说话方式）",
    "主人、家人与恋人边界",
    "关系与边界",
    "规矩·掉线·机器人",
    "规矩·机器人·游戏·怎么长",
    "查证、出处与旧事",
    "别乱说·链接·查证",
    "身份边界（小满/小鱼别混）",
]


def digest_rules(rules):
    payload = [
        {"name": str(r.get("name", "")), "content": str(r.get("content", ""))}
        for r in rules
    ]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/root/AstrBot")
    ap.add_argument("--bot", default="")
    ap.add_argument("--names", default="")
    args = ap.parse_args()

    root = Path(args.root)
    db_path = root / "data" / "plugin_data" / "astrbot_plugin_long_memory_agent" / "memory.db"
    data_dir = root / "data" / "plugin_data" / "astrbot_plugin_identity_guard"
    data_dir.mkdir(parents=True, exist_ok=True)
    if not db_path.exists():
        print(f"找不到记忆库：{db_path}")
        return 2

    con = sqlite3.connect(str(db_path), timeout=15)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(prompt_injections)")]
        if not cols:
            print("记忆库里没有 prompt_injections 表")
            return 2
        rows = con.execute(
            "SELECT name, content, enabled, sort_order FROM prompt_injections"
        ).fetchall()
        by_name = {r[0]: r for r in rows}
        if args.names:
            names = [x.strip() for x in args.names.split(",") if x.strip()]
        else:
            names = [
                n
                for n in CORE_CANDIDATES
                if n in by_name and int(by_name[n][2] or 0) == 1
            ]
        if not names:
            print("没有可迁移的核心规则（或传 --names）")
            return 3
        missing = [n for n in names if n not in by_name]
        if missing:
            print("以下规则名不存在：" + "、".join(missing))
            return 3
        archive_path = data_dir / "archive.json"
        existing = []
        before_digest = ""
        if archive_path.exists():
            try:
                old = json.loads(archive_path.read_text(encoding="utf-8"))
                existing = list(old.get("rules") or [])
                before_digest = digest_rules(existing)
            except Exception:
                existing = []
        existing_names = {r.get("name") for r in existing}
        added = [
            {"name": n, "content": by_name[n][1], "protected": True}
            for n in names
            if n not in existing_names
        ]
        if not added:
            print("这些规则已在封存档案里，无需迁移")
            return 0
        rules = existing + added
        write_json(
            data_dir / "migrated_from_db.json",
            {
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "bot": args.bot,
                "rules": [{"name": n, "content": by_name[n][1], "enabled": by_name[n][2]} for n in names],
            },
        )
        digest = digest_rules(rules)
        write_json(data_dir / "archive.json", {"version": 1, "rules": rules})
        write_json(
            data_dir / "seal.json",
            {"sha256": digest, "sealed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "count": len(rules)},
        )
        write_json(data_dir / "backup" / "good.archive.json", {"version": 1, "rules": rules})
        write_json(data_dir / "backup" / "good.seal.json", {"sha256": digest})
        with (data_dir / "revisions.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "actor": "migration",
                        "reason": "从 prompt_injections 迁入/补进封存档案",
                        "before": before_digest,
                        "after": digest,
                        "names": names,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        placeholders = ",".join("?" * len(names))
        cur = con.execute(
            f"DELETE FROM prompt_injections WHERE name IN ({placeholders})", names
        )
        con.commit()
        print(f"已迁移 {len(rules)} 条规则进封存档案；从规则表删除 {cur.rowcount} 行；digest={digest[:12]}")
        for r in rules:
            print(f"- {r['name']}（{len(r['content'])} 字）")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
