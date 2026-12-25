# -*- coding: utf-8 -*-
"""主题 Wiki 知识层 + 来源锚点 + 断链维护（2026-12-26 借 ProjectViVY 第 7 集 / 36 WikiSkill）。

- 每条主题 Wiki 必须带来源锚点（message_id / entry_id / url 至少一个），
  没有来源的条目不收，防止"记忆里编出来的知识"变成 wiki；
- 更新覆盖前先读旧值（旧内容留 evidence 可回滚）；
- 来源锚点指向的记忆条目被删/归档后，锚点算断链，列出待维护清单；
- 纯函数，存取在 storage。
"""
from __future__ import annotations

import json
from typing import Any


def topic_key(topic: Any) -> str:
    text = " ".join(str(topic or "").split()).strip().lower()
    return text[:80]


def normalize_sources(sources: Any) -> list[dict]:
    out: list[dict] = []
    if isinstance(sources, str):
        text = sources.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    sources = parsed
                else:
                    sources = [text]
            except Exception:
                sources = [part.strip() for part in text.replace("\n", ",").split(",")]
        else:
            sources = [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]
    for item in sources or ():
        if isinstance(item, str):
            ref = item.strip()
            if ref:
                out.append({"ref": ref})
            continue
        if isinstance(item, dict):
            ref = str(item.get("ref") or item.get("id") or item.get("message_id")
                      or item.get("entry_id") or item.get("url") or "").strip()
            if ref:
                out.append({"ref": ref,
                            "kind": str(item.get("kind") or "ref"),
                            "quote": str(item.get("quote") or "")[:300]})
    seen = set()
    uniq = []
    for src in out:
        if src["ref"] in seen:
            continue
        seen.add(src["ref"])
        uniq.append(src)
    return uniq[:12]


def validate(topic: Any, content: Any, sources: Any) -> tuple[str, str, list[dict]]:
    """校验一条主题 Wiki；不合规抛 ValueError。返回 (topic, content, sources)。"""
    name = " ".join(str(topic or "").split()).strip()
    body = str(content or "").strip()
    srcs = normalize_sources(sources)
    if not name:
        raise ValueError("主题名不能为空")
    if len(name) > 80:
        raise ValueError("主题名太长（≤80 字）")
    if not body:
        raise ValueError("内容不能为空")
    if len(body) > 4000:
        raise ValueError("内容超过 4000 字，请精简")
    if not srcs:
        raise ValueError("缺少来源锚点：至少给一个 message_id/entry_id/url")
    return name, body, srcs


def broken_anchors(entries: Any, existing_ids: Any) -> list[dict]:
    """找出指向已不存在条目的来源锚点（断链）。existing_ids 为仍存在的 id 集合。"""
    present = {str(x) for x in (existing_ids or ())}
    broken: list[dict] = []
    for entry in entries or ():
        try:
            srcs = json.loads(entry["sources_json"]) if isinstance(entry, dict) else []
        except Exception:
            srcs = []
        for src in srcs or ():
            ref = str((src or {}).get("ref") or "")
            if not ref:
                continue
            if ref.startswith("http://") or ref.startswith("https://"):
                continue
            if ref not in present:
                broken.append({"topic": str(entry.get("topic") or ""),
                               "ref": ref, "kind": str((src or {}).get("kind") or "")})
    return broken


def render_markdown(entries: Any) -> str:
    lines = ["# 主题 Wiki", ""]
    for entry in entries or ():
        try:
            srcs = json.loads(entry["sources_json"]) if isinstance(entry, dict) else []
        except Exception:
            srcs = []
        lines.append("## %s" % (entry.get("topic") or entry.get("topic_key") or "?"))
        lines.append("")
        lines.append(str(entry.get("content") or "").strip())
        lines.append("")
        for src in srcs or ():
            quote = str((src or {}).get("quote") or "").strip()
            lines.append("- 来源 %s%s" % ((src or {}).get("ref") or "", ("：" + quote) if quote else ""))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
