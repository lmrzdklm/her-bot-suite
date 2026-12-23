"""身份规则封存的核心逻辑（纯函数为主，可独立单测）。

数据放在 data/plugin_data/astrbot_plugin_identity_guard/：
- archive.json     封存的核心规则（唯一真相）
- seal.json        规则内容的 sha256 校验码
- backup/good.*    上一次校验通过的副本，被改坏时回退
- pending.jsonl    角色申报、等待主人审批的新特质
- revisions.jsonl  每次审批修改的前/后哈希留痕
- denials.jsonl    越权/篡改/重复注入的拦截记录
- shadow.jsonl     影子模式下本来会注入的内容
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

ARCHIVE_HEADER = "【核心规则·已封存】"
MARKER = "【核心规则·已封存】"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def digest_rules(rules: list[dict[str, Any]]) -> str:
    """对规则列表（name + content）算稳定哈希；顺序、文本任一改动都会变。"""
    payload = [
        {"name": str(r.get("name", "")), "content": str(r.get("content", ""))}
        for r in rules
    ]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class GuardStore:
    def __init__(
        self,
        data_dir: str | Path,
        memory_db: str | Path | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.dir = Path(data_dir)
        self.memory_db = Path(memory_db) if memory_db else None
        self._log = log or (lambda msg: None)
        self.rules: list[dict[str, Any]] = []
        self.status = "empty"
        self._last_drift_check = 0.0

    # ---------------------------------------------------------------- 读写
    def _path(self, name: str) -> Path:
        return self.dir / name

    def _append(self, name: str, record: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self._path(name).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _write_json(self, name: str, payload: Any) -> None:
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        os.replace(tmp, path)

    def _read_json(self, name: str) -> Any | None:
        try:
            return json.loads(self._path(name).read_text(encoding="utf-8"))
        except Exception:
            return None

    def _deny(self, kind: str, detail: str) -> None:
        rec = {"at": _now(), "kind": kind, "detail": detail}
        self._append("denials.jsonl", rec)
        self._log(f"[identity-guard] 拦截 {kind}：{detail}")

    # ---------------------------------------------------------------- 加载与校验
    def load(self) -> str:
        """返回状态：ok / empty / tampered。篡改时回退到上次通过校验的副本。"""
        archive = self._read_json("archive.json")
        seal = self._read_json("seal.json")
        if not isinstance(archive, dict) or not archive.get("rules"):
            self.rules = []
            self.status = "empty"
            return self.status
        rules = archive.get("rules") or []
        actual = digest_rules(rules)
        stored = (seal or {}).get("sha256", "")
        if stored and stored == actual:
            self.rules = rules
            self.status = "ok"
            self._save_good(rules, stored)
            return self.status

        # 校验不过：先看看备份是不是好的
        self._deny(
            "档案被改动",
            f"seal={stored[:12] or '-'} actual={actual[:12]}",
        )
        good = self._read_json("backup/good.archive.json")
        good_seal = self._read_json("backup/good.seal.json")
        if isinstance(good, dict) and isinstance(good_seal, dict):
            good_rules = good.get("rules") or []
            if digest_rules(good_rules) == good_seal.get("sha256"):
                self.rules = good_rules
                self.status = "tampered"
                # 用备份恢复正本，保证下一轮还能正常注入
                self._write_json("archive.json", good)
                self._write_json("seal.json", good_seal)
                return self.status
        self.rules = []
        self.status = "tampered"
        return self.status

    def _save_good(self, rules: list[dict[str, Any]], digest: str) -> None:
        good = self._read_json("backup/good.seal.json") or {}
        if good.get("sha256") == digest:
            return
        self._write_json("backup/good.archive.json", {"version": 1, "rules": rules})
        self._write_json("backup/good.seal.json", {"sha256": digest})

    def valid_rules(self) -> list[dict[str, Any]]:
        """返回当前规则；每次读都重校验，被改坏就回退或返回空。"""
        if self.status in ("empty", "tampered"):
            # tampered 已在 load() 里恢复或清空，再 load 一次刷新状态
            self.load()
        archive = self._read_json("archive.json")
        seal = self._read_json("seal.json")
        if not isinstance(archive, dict):
            return []
        rules = archive.get("rules") or []
        stored = (seal or {}).get("sha256", "")
        if stored and digest_rules(rules) == stored:
            self.rules = rules
            return rules
        ok = self.load()
        return self.rules if ok in ("ok", "tampered") else []

    def injection_text(self) -> str:
        rules = self.valid_rules()
        if not rules:
            return ""
        return ARCHIVE_HEADER + "\n" + "\n\n".join(
            str(r.get("content", "")).strip() for r in rules if r.get("content")
        )

    def protected_names(self) -> list[str]:
        return [str(r.get("name", "")) for r in self.valid_rules() if r.get("name")]

    # ---------------------------------------------------------------- 封存/修改
    def save_sealed(
        self, rules: list[dict[str, Any]], actor: str = "owner", reason: str = ""
    ) -> str:
        old = self.valid_rules()
        old_digest = digest_rules(old) if old else ""
        new_digest = digest_rules(rules)
        self._write_json("archive.json", {"version": 1, "rules": rules})
        self._write_json(
            "seal.json",
            {"sha256": new_digest, "sealed_at": _now(), "count": len(rules)},
        )
        self._save_good(rules, new_digest)
        self.rules = rules
        self.status = "ok"
        self._append(
            "revisions.jsonl",
            {
                "at": _now(),
                "actor": actor,
                "reason": reason,
                "before": old_digest,
                "after": new_digest,
                "names": [r.get("name") for r in rules],
            },
        )
        return new_digest

    # ---------------------------------------------------------------- 角色申报
    def pending_items(self) -> list[dict[str, Any]]:
        path = self._path("pending.jsonl")
        if not path.exists():
            return []
        items: dict[str, dict[str, Any]] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            pid = rec.get("id")
            if not pid:
                continue
            if rec.get("event"):
                items.setdefault(pid, {}).update(rec)
                items[pid]["status"] = rec.get("status", "pending")
            else:
                items.setdefault(pid, {}).update(rec)
        return sorted(items.values(), key=lambda x: x.get("id", ""))

    def propose(
        self, trait: str, reason: str, example: str, source: str = "role"
    ) -> str:
        trait = (trait or "").strip()
        reason = (reason or "").strip()
        example = (example or "").strip()
        if not trait:
            return "申报失败：特质句不能为空"
        if len(trait) > 300:
            trait = trait[:300]
        pending = [p for p in self.pending_items() if p.get("status") == "pending"]
        if len(pending) >= 5:
            return "申报失败：待审批的已有 5 条，先等主人处理"
        pid = f"p{int(time.time())}-{len(pending) + 1}"
        rec = {
            "id": pid,
            "trait": trait,
            "reason": reason[:200],
            "example": example[:200],
            "source": source,
            "status": "pending",
            "at": _now(),
        }
        self._append("pending.jsonl", rec)
        return f"已申报（{pid}），等主人审批；未获批前不会生效。"

    def resolve(self, pid: str, approve: bool, by: str = "owner") -> str:
        items = self.pending_items()
        target = next((x for x in items if x.get("id") == pid), None)
        if not target:
            return f"没有找到申报编号 {pid}"
        if target.get("status") != "pending":
            return f"{pid} 已经处理过（{target.get('status')}）"
        status = "approved" if approve else "rejected"
        self._append(
            "pending.jsonl", {"id": pid, "event": True, "status": status, "by": by, "at": _now()}
        )
        if not approve:
            return f"已驳回 {pid}"
        rules = [dict(r) for r in self.valid_rules()]
        title = "自长特质" if target.get("source") == "role" else "主人新增规则"
        name = f"{title}·{pid}"
        content = target.get("trait", "")
        if target.get("reason"):
            content += f"（理由：{target['reason']}）"
        if target.get("example"):
            content += f"（例子：{target['example']}）"
        rules.append({"name": name, "content": content, "protected": True})
        self.save_sealed(rules, actor=by, reason=f"批准申报 {pid}")
        return f"已批准 {pid}，封存规则已更新（共 {len(rules)} 条）"

    # ---------------------------------------------------------------- 防绕过
    def check_db_drift(self, force: bool = False) -> int:
        """若被保护规则名重新出现在长程记忆提示词表里，禁用并记一笔。"""
        if not self.memory_db or not self.memory_db.exists():
            return 0
        now = time.time()
        if not force and now - self._last_drift_check < 60:
            return 0
        self._last_drift_check = now
        names = self.protected_names()
        if not names:
            return 0
        changed = 0
        try:
            con = sqlite3.connect(str(self.memory_db), timeout=10)
            try:
                placeholders = ",".join("?" * len(names))
                rows = con.execute(
                    f"SELECT name, enabled FROM prompt_injections WHERE name IN ({placeholders})",
                    names,
                ).fetchall()
                for name, enabled in rows:
                    if enabled:
                        con.execute(
                            "UPDATE prompt_injections SET enabled=0 WHERE name=?", (name,)
                        )
                        changed += 1
                    self._deny("规则库重复出现", f"prompt_injections 里出现受保护规则「{name}」，已禁用")
                if changed:
                    con.commit()
            finally:
                con.close()
        except Exception as exc:
            self._log(f"[identity-guard] 检查规则库失败：{exc}")
        return changed

    def shadow_record(self, text: str) -> None:
        self._append("shadow.jsonl", {"at": _now(), "text": text})
