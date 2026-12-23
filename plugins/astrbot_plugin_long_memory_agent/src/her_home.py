#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""她自己的家（最小版）· 2026-12-01

设计口径（来自 dsh-fish / yushen-dx / 视频那一集）：

- `events.jsonl`：**唯一事实流**，一行一事，只追加不删；每行带校验链（prev/line sha256），
  改一行整条链就对不上——改了就是改了，能查出来。
- `state.json`：**派生快照**，删掉能由事件流完整重算。
- `notes.json`：她自己的便条；系统不替她划掉。
- `works.json`：她留下的东西的索引（文件本身不收，只记位置/摘要）。
- `recall`：关键字 + 时间衰减 + 被想起过的加权，先做可解释的简单版。

还没接线：这里只是文件层，插件那边还没挂工具。先让数据形状立住。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import time

EVENTS = "events.jsonl"
STATE = "state.json"
NOTES = "notes.json"
WORKS = "works.json"
META = "meta.json"
SELF = "self.json"
SELF_HISTORY = "self_history.jsonl"

# ── 核心层（2026-12-01 A：锁死 + 剧变拦截）────────────────────────
# 三个字段写死后锁定：自动演化/她自己的写入一律改不动，只有主人能改。
# 改的时候还要过「剧变拦截」：新叙事和旧叙事的字符 3-gram/Difflib 相似度
# < 0.35 直接拒绝落盘——防「一觉醒来变成另一个人」。
SELF_FIELDS = ("boundaries", "existence_fear", "existence_anchor")
SELF_FIELD_LABELS = {
    "boundaries": "底线（绝不越过的线）",
    "existence_fear": "最怕的（存在性恐惧）",
    "existence_anchor": "存在的锚（靠什么确认自己是自己）",
}
SELF_SIM_THRESHOLD = 0.35
SELF_NARRATIVE_LIMIT = 1200
SELF_FIELD_LIMIT = 400

_SELF_PUNCT = re.compile(r"[\s，。；：、！？,.;:!?\"'“”‘’（）()【】\[\]…—\-~·]+")


def self_default() -> dict:
    return {
        "v": 1,
        "locked": True,
        "fields": {key: "" for key in SELF_FIELDS},
        "narrative": "",
        "updated_at": 0.0,
        "updated_by": "",
        "revisions": 0,
    }


def normalize_self_text(text: object) -> str:
    """去标点空白转小写：只留「话本身」，相似度不被格式差异污染。"""
    return _SELF_PUNCT.sub("", str(text or "").lower())


def trigram_similarity(left: object, right: object) -> float:
    """字符 3-gram Jaccard 与 Difflib 相似度取大（任一为空按 1.0 = 不算剧变）。"""
    a = normalize_self_text(left)
    b = normalize_self_text(right)
    if not a or not b:
        return 1.0
    def grams(text: str) -> set[str]:
        if len(text) <= 3:
            return {text}
        return {text[i:i + 3] for i in range(len(text) - 2)}
    ga, gb = grams(a), grams(b)
    jaccard = len(ga & gb) / max(1, len(ga | gb))
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    return round(max(jaccard, ratio), 4)

RECALL_HALF_LIFE_DAYS = 21.0     # 半衰：21 天前的普通事只算一半
RECALL_HIT_BONUS = 1.35          # 被想起过（hits>0）加权


def resolve_dir(configured: str, *, fallback_root: str = "") -> str:
    """配置里的家目录：留空就落到 fallback_root（默认 ~/her_home）。"""
    text = str(configured or "").strip()
    if text:
        return os.path.abspath(os.path.expanduser(text))
    root = str(fallback_root or "").strip() or os.path.join(
        os.path.expanduser("~"), "her_home")
    return os.path.abspath(os.path.expanduser(root))


def _atomic_write(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".her-home-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class HerHome:
    def __init__(self, directory: str) -> None:
        self.dir = os.path.abspath(directory)
        os.makedirs(self.dir, exist_ok=True)
        self.events_path = os.path.join(self.dir, EVENTS)
        self.state_path = os.path.join(self.dir, STATE)
        self.notes_path = os.path.join(self.dir, NOTES)
        self.works_path = os.path.join(self.dir, WORKS)
        self.meta_path = os.path.join(self.dir, META)
        self.self_path = os.path.join(self.dir, SELF)
        self.self_history_path = os.path.join(self.dir, SELF_HISTORY)
        self._load_meta()

    # ── 元信息 / 校验链 ──────────────────────────────────
    def _load_meta(self) -> None:
        try:
            self.meta = json.load(open(self.meta_path, encoding="utf-8"))
        except Exception:
            self.meta = {"version": 1, "lines": 0, "last_sha": "", "chain_ok": True}
        if not isinstance(self.meta, dict):
            self.meta = {"version": 1, "lines": 0, "last_sha": "", "chain_ok": True}

    def _save_meta(self) -> None:
        _atomic_write(self.meta_path, json.dumps(self.meta, ensure_ascii=False, indent=1))

    # ── 核心层：self.json（只读 + 剧变拦截）───────────────
    def load_self(self) -> dict:
        """读核心层；文件缺/坏/被改成 locked=false 都按「锁死」处理。"""
        raw: dict = {}
        try:
            data = json.load(open(self.self_path, encoding="utf-8"))
            if isinstance(data, dict):
                raw = data
        except Exception:
            raw = {}
        state = self_default()
        fields = raw.get("fields")
        if isinstance(fields, dict):
            for key in SELF_FIELDS:
                if fields.get(key):
                    state["fields"][key] = str(fields[key])[:SELF_FIELD_LIMIT]
        if raw.get("narrative"):
            state["narrative"] = str(raw["narrative"])[:SELF_NARRATIVE_LIMIT]
        for key in ("updated_at", "updated_by", "revisions"):
            if raw.get(key) not in (None, ""):
                state[key] = raw[key] if key != "revisions" else int(raw.get(key) or 0)
        state["locked"] = True   # 锁死不可由文件内容关掉
        return state

    def _self_body(self, state: dict | None = None) -> str:
        """参与相似度比较的正文：叙事 + 三个字段（空字段不掺）。"""
        data = state if isinstance(state, dict) else self.load_self()
        pieces: list[str] = []
        narrative = str(data.get("narrative") or "").strip()
        if narrative:
            pieces.append(narrative)
        fields = data.get("fields") or {}
        for key in SELF_FIELDS:
            value = str(fields.get(key) or "").strip()
            if value:
                pieces.append(value)
        return "\n".join(pieces)

    def self_text(self) -> str:
        """渲染给 look 看的核心层（锁死的东西也让她看得见）。"""
        state = self.load_self()
        body = self._self_body(state)
        if not body:
            return "核心层（锁死，只有主人能改）：还没写，等你和主人一起定。"
        lines = ["核心层（锁死，只有主人能改）："]
        fields = state.get("fields") or {}
        for key in SELF_FIELDS:
            value = str(fields.get(key) or "").strip()
            if value:
                lines.append("- %s：%s" % (SELF_FIELD_LABELS[key], value))
        narrative = str(state.get("narrative") or "").strip()
        if narrative:
            lines.append("- 她是谁：%s" % narrative)
        return "\n".join(lines)

    def self_locked(self) -> bool:
        return True

    def update_self(self, *, by: str, narrative: str | None = None,
                    fields: dict | None = None, force: bool = False) -> dict:
        """改核心层。只有主人（by='owner'）能进；剧变（相似度<0.35）默认拒绝。

        返回 {ok, reason, similarity, state?}。任何非法输入都不落盘。
        """
        if str(by or "").strip().lower() != "owner":
            return {"ok": False, "reason": "locked", "similarity": None,
                    "message": "核心层锁死：那是谁/底线/最怕的东西，自动演化和她自己都改不了，"
                               "只有主人能改。"}
        state = self.load_self()
        old_body = self._self_body(state)
        new_state = json.loads(json.dumps(state, ensure_ascii=False))
        if narrative is not None:
            new_state["narrative"] = str(narrative or "").strip()[:SELF_NARRATIVE_LIMIT]
        if fields is not None:
            if not isinstance(fields, dict):
                return {"ok": False, "reason": "bad_fields", "similarity": None}
            for key, value in fields.items():
                if key not in SELF_FIELDS:
                    return {"ok": False, "reason": "bad_field",
                            "similarity": None, "message": "没有这个核心层字段：%s" % key}
                new_state["fields"][key] = str(value or "").strip()[:SELF_FIELD_LIMIT]
        new_body = self._self_body(new_state)
        if not new_body.strip():
            return {"ok": False, "reason": "empty", "similarity": None,
                    "message": "核心层不能清空；要改就写新内容。"}
        similarity = trigram_similarity(old_body, new_body) if old_body else 1.0
        if old_body and similarity < SELF_SIM_THRESHOLD and not force:
            return {"ok": False, "reason": "dramatic_change",
                    "similarity": similarity, "threshold": SELF_SIM_THRESHOLD,
                    "message": "新旧叙事相似度 %.2f < %.2f，拒绝落盘（剧变拦截）。"
                               "确实要换一个人，让主人加 force。" % (similarity, SELF_SIM_THRESHOLD)}
        # 变化可追溯：旧版本先追加到 self_history.jsonl，再写新版（不删历史）
        if old_body:
            try:
                history = {"ts": round(time.time(), 3), "by": str(by)[:20],
                           "similarity": similarity, "force": bool(force),
                           "body": old_body[:SELF_NARRATIVE_LIMIT + SELF_FIELD_LIMIT * 3]}
                with open(self.self_history_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(history, ensure_ascii=False, sort_keys=True) + "\n")
            except OSError:
                pass
        new_state["updated_at"] = round(time.time(), 3)
        new_state["updated_by"] = str(by)[:20]
        new_state["revisions"] = int(state.get("revisions") or 0) + 1
        new_state["locked"] = True
        _atomic_write(self.self_path, json.dumps(new_state, ensure_ascii=False, indent=1))
        return {"ok": True, "reason": "saved", "similarity": similarity,
                "state": new_state}

    # ── 事件流 ────────────────────────────────────────────
    def append_event(self, kind: str, text: str, *, who: str = "", source: str = "",
                     topic: str = "", ts: float | None = None, extra: dict | None = None) -> dict:
        kind = str(kind or "note")[:20]
        text = str(text or "").strip()
        if not text:
            raise ValueError("事件正文不能为空")
        at = float(ts if ts is not None else time.time())
        prev = str(self.meta.get("last_sha") or "")
        record = {"ts": round(at, 3), "kind": kind, "who": str(who or "")[:24],
                  "source": str(source or "")[:24], "topic": str(topic or "")[:24],
                  "text": text[:4000], "prev": prev}
        if extra:
            record["extra"] = extra
        raw = json.dumps(record, ensure_ascii=False, sort_keys=True)
        record["line_sha"] = _sha(raw)
        with open(self.events_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        self.meta["lines"] = int(self.meta.get("lines", 0)) + 1
        self.meta["last_sha"] = record["line_sha"]
        self._save_meta()
        return record

    def iter_events(self):
        """按行读；坏行跳过（JSONL 追加写中断不会带坏整份）。"""
        try:
            with open(self.events_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict):
                        yield record
        except OSError:
            return

    def verify_chain(self) -> dict:
        """校验链：每行 prev 必须等于上一行的 line_sha，行数与 meta 对得上。"""
        prev = ""
        lines = 0
        bad: list[int] = []
        for record in self.iter_events():
            lines += 1
            calc = record.get("line_sha")
            body = {k: v for k, v in record.items() if k != "line_sha"}
            if str(record.get("prev") or "") != prev or calc != _sha(
                    json.dumps(body, ensure_ascii=False, sort_keys=True)):
                bad.append(lines)
            prev = str(calc or "")
        ok = (not bad and lines == int(self.meta.get("lines", 0))
              and prev == str(self.meta.get("last_sha") or ""))
        return {"ok": ok, "lines": lines, "bad_lines": bad[:10],
                "meta_lines": int(self.meta.get("lines", 0))}

    # ── 派生快照 ──────────────────────────────────────────
    def rebuild_state(self) -> dict:
        kinds: dict[str, int] = {}
        days: dict[str, int] = {}
        topics: dict[str, int] = {}
        who: dict[str, int] = {}
        first_ts = 0.0
        last_ts = 0.0
        count = 0
        for record in self.iter_events():
            count += 1
            ts = float(record.get("ts") or 0)
            first_ts = ts if not first_ts else min(first_ts, ts)
            last_ts = max(last_ts, ts)
            kind = str(record.get("kind") or "")
            kinds[kind] = kinds.get(kind, 0) + 1
            day = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""
            if day:
                days[day] = days.get(day, 0) + 1
            topic = str(record.get("topic") or "")
            if topic:
                topics[topic] = topics.get(topic, 0) + 1
            speaker = str(record.get("who") or "")
            if speaker:
                who[speaker] = who.get(speaker, 0) + 1
        notes = self._load_notes()
        state = {
            "rebuilt_at": round(time.time(), 3),
            "events": count,
            "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])[:12]),
            "days": dict(sorted(days.items())[-30:]),
            "topics": dict(sorted(topics.items(), key=lambda kv: -kv[1])[:12]),
            "who": dict(sorted(who.items(), key=lambda kv: -kv[1])[:12]),
            "first_ts": round(first_ts, 3),
            "last_ts": round(last_ts, 3),
            "open_notes": len([n for n in notes.get("notes", []) if not n.get("done")]),
            "works": len(self._load_works().get("works", [])),
            "chain": self.verify_chain()["ok"],
        }
        _atomic_write(self.state_path, json.dumps(state, ensure_ascii=False, indent=1))
        return state

    def load_state(self) -> dict:
        try:
            return json.load(open(self.state_path, encoding="utf-8"))
        except Exception:
            return self.rebuild_state()

    # ── 便条 ──────────────────────────────────────────────
    def _load_notes(self) -> dict:
        try:
            data = json.load(open(self.notes_path, encoding="utf-8"))
            return data if isinstance(data, dict) else {"notes": []}
        except Exception:
            return {"notes": []}

    def _save_notes(self, data: dict) -> None:
        _atomic_write(self.notes_path, json.dumps(data, ensure_ascii=False, indent=1))

    def note_add(self, text: str, *, topic: str = "") -> dict:
        text = str(text or "").strip()
        if not text:
            raise ValueError("便条正文不能为空")
        data = self._load_notes()
        note = {"id": int(time.time() * 1000) % 10 ** 9, "ts": round(time.time(), 3),
                "text": text[:500], "topic": str(topic or "")[:24], "done": False}
        data.setdefault("notes", []).append(note)
        self._save_notes(data)
        return note

    def notes_open(self) -> list[dict]:
        return [n for n in self._load_notes().get("notes", []) if not n.get("done")]

    def note_done(self, note_id: int) -> bool:
        data = self._load_notes()
        hit = False
        for note in data.get("notes", []):
            if int(note.get("id", -1)) == int(note_id):
                note["done"] = True
                note["done_at"] = round(time.time(), 3)
                hit = True
        if hit:
            self._save_notes(data)
        return hit

    # ── 作品索引 ──────────────────────────────────────────
    def _load_works(self) -> dict:
        try:
            data = json.load(open(self.works_path, encoding="utf-8"))
            return data if isinstance(data, dict) else {"works": []}
        except Exception:
            return {"works": []}

    def work_add(self, name: str, path: str, *, kind: str = "", note: str = "") -> dict:
        data = self._load_works()
        item = {"name": str(name or "")[:60], "path": str(path or "")[:400],
                "kind": str(kind or "")[:20], "note": str(note or "")[:200],
                "ts": round(time.time(), 3)}
        data.setdefault("works", []).append(item)
        _atomic_write(self.works_path, json.dumps(data, ensure_ascii=False, indent=1))
        return item

    # ── 翻回来（关键词 + 半衰 + 被想起加权） ──────────────
    def recall(self, query: str, *, limit: int = 8, now: float | None = None) -> list[dict]:
        words = [w for w in re.split(r"[\s,，。、；;]+", str(query or "")) if w]
        if not words:
            return []
        now = float(now if now is not None else time.time())
        hits: list[dict] = []
        for record in self.iter_events():
            text = str(record.get("text") or "")
            topic = str(record.get("topic") or "")
            score = 0.0
            for word in words:
                if word in text:
                    score += 2.0
                elif word in topic:
                    score += 1.2
            if score <= 0:
                continue
            age_days = max(0.0, (now - float(record.get("ts") or now)) / 86400.0)
            decay = 0.5 ** (age_days / RECALL_HALF_LIFE_DAYS)
            score *= decay
            if int(record.get("hits", 0) or 0) > 0:
                score *= 1.0 + 0.1 * min(5, int(record.get("hits", 0)))
            hits.append({"ts": record.get("ts"), "kind": record.get("kind"),
                         "who": record.get("who"), "topic": topic,
                         "text": text[:200], "score": round(score, 3)})
        hits.sort(key=lambda item: item["score"], reverse=True)
        return hits[:limit]

    # ── 状态行 ────────────────────────────────────────────
    def status_line(self) -> str:
        state = self.load_state()
        pieces = ["事件 %d 条" % int(state.get("events", 0)),
                  "便条 %d 张" % int(state.get("open_notes", 0)),
                  "作品 %d 件" % int(state.get("works", 0))]
        if not state.get("chain", True):
            pieces.append("⚠️ 事件流校验不通过")
        return "；".join(pieces)


def look_text(home: "HerHome", *, recent: int = 5) -> str:
    """一眼看家里：几条事件、便条、作品 + 最近几条事件 + 未完成便条。"""
    lines = [home.status_line()]
    try:
        lines.append(home.self_text())
    except Exception:
        pass
    records = list(home.iter_events())
    records = records[-max(1, int(recent)):]
    if records:
        lines.append("最近：")
        for record in records:
            when = time.strftime("%m-%d %H:%M", time.localtime(float(record.get("ts") or 0)))
            lines.append("- %s %s：%s" % (when, record.get("kind") or "",
                                          str(record.get("text") or "")[:120]))
    notes = home.notes_open()[:5]
    if notes:
        lines.append("未完成的便条：")
        for note in notes:
            lines.append("- #%s %s" % (note.get("id"), str(note.get("text") or "")[:100]))
    return "\n".join(lines)


def main(argv=None) -> int:
    home_default = os.environ.get("HER_HOME") or os.path.join(
        os.path.expanduser("~"), "her_home")
    ap = argparse.ArgumentParser(description="她自己的家（最小版）")
    ap.add_argument("--home", default=home_default)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("event")
    p.add_argument("kind")
    p.add_argument("text")
    p.add_argument("--who", default="")
    p.add_argument("--source", default="")
    p.add_argument("--topic", default="")

    p = sub.add_parser("note")
    p.add_argument("text")
    p.add_argument("--topic", default="")

    p = sub.add_parser("recall")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=8)

    sub.add_parser("rebuild")
    sub.add_parser("status")
    sub.add_parser("verify")

    args = ap.parse_args(argv)
    home = HerHome(args.home)
    if args.cmd == "event":
        home.append_event(args.kind, args.text, who=args.who, source=args.source,
                          topic=args.topic)
        print(home.status_line())
    elif args.cmd == "note":
        note = home.note_add(args.text, topic=args.topic)
        print("记下了便条 #%s" % note["id"])
    elif args.cmd == "recall":
        for hit in home.recall(args.query, limit=args.limit):
            print("%s | %s | %.2f | %s" % (
                time.strftime("%m-%d %H:%M", time.localtime(float(hit["ts"] or 0))),
                hit.get("kind"), hit["score"], hit.get("text", "")[:80]))
    elif args.cmd == "rebuild":
        print(json.dumps(home.rebuild_state(), ensure_ascii=False, indent=1))
    elif args.cmd == "status":
        print(home.status_line())
    elif args.cmd == "verify":
        print(json.dumps(home.verify_chain(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
