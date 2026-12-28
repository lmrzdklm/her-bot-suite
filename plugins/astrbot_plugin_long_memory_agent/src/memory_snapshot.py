# -*- coding: utf-8 -*-
"""人类可读的 Markdown 记忆快照：把记忆库按会话与主题导出成能直接翻的 md。

输入就是 export_memory() 导出的同一份表数据（与 JSON 记忆包一致），不再查库：
- 按会话（scope）分节；会话内按记忆类别（事实/偏好/话题/…）分组；
- 附人物印象、群内黑话、群说话风格三个小节；
- 内容完全由数据决定、不含运行时时间戳：内容没变 write_if_changed() 不重写文件。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

KIND_LABELS = {
    "fact": "事实",
    "preference": "偏好",
    "relationship": "关系",
    "topic": "话题",
    "decision": "决定",
    "task": "任务",
    "rule": "规则",
    "conflict": "冲突",
}


def _clean(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _rows(tables: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    raw = tables.get(name) or []
    if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes, Mapping)):
        return [dict(row) for row in raw if isinstance(row, Mapping)]
    return []


def _scope_label(scope_row: Mapping[str, Any] | None, scope_id: str) -> str:
    row = scope_row or {}
    for key in ("display_name", "tag", "conversation_id"):
        text = _clean(row.get(key), 60)
        if text:
            return text
    return f"会话 {str(scope_id or '?')[:8]}"


def _render_group(lines: list[str], title: str, items: list[str]) -> None:
    if not items:
        return
    lines.append(f"### {title}（{len(items)}）")
    lines.extend(items)
    lines.append("")


def render(tables: Mapping[str, Any]) -> str:
    """把记忆导出表渲染成一份按会话/主题分组的 Markdown 文本。"""
    scopes = {str(row.get("scope_id") or ""): row for row in _rows(tables, "scopes")}
    entries = [row for row in _rows(tables, "catalog_entries")
               if str(row.get("status") or "active") == "active"]
    impressions = _rows(tables, "user_impressions")
    lexicon = _rows(tables, "group_lexicon")
    styles = _rows(tables, "group_style_rules")

    known_scopes = set(scopes)
    for group in (entries, impressions, lexicon, styles):
        for row in group:
            if row.get("scope_id"):
                known_scopes.add(str(row.get("scope_id")))
    ordered = sorted(known_scopes)

    by_scope: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for name, rows in (("entries", entries), ("impressions", impressions),
                       ("lexicon", lexicon), ("styles", styles)):
        for row in rows:
            sid = str(row.get("scope_id") or "")
            by_scope.setdefault(sid, {}).setdefault(name, []).append(row)

    lines: list[str] = [
        "# 记忆快照",
        "",
        "> 从记忆库导出的人类可读版本，按会话和主题分组，可直接翻阅；"
        "内容没变时不会重写本文件。完整的可导入记忆包请用 JSON 导出。",
        "",
        f"统计：记忆 {len(entries)} 条，人物印象 {len(impressions)} 条，"
        f"群内黑话 {len(lexicon)} 条，群说话风格 {len(styles)} 条。",
        "",
    ]

    rendered_any = False
    for sid in ordered:
        bucket = by_scope.get(sid) or {}
        scope_entries = bucket.get("entries") or []
        scope_impr = bucket.get("impressions") or []
        scope_lex = bucket.get("lexicon") or []
        scope_styles = bucket.get("styles") or []
        if not (scope_entries or scope_impr or scope_lex or scope_styles):
            continue
        rendered_any = True
        lines.append(f"## {_scope_label(scopes.get(sid), sid)}")
        lines.append("")

        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in scope_entries:
            grouped.setdefault(str(row.get("kind") or "other"), []).append(row)
        for kind in sorted(grouped, key=lambda k: (k not in KIND_LABELS, k)):
            rows = sorted(grouped[kind],
                          key=lambda r: (-float(r.get("importance") or 0),
                                         str(r.get("subject") or "")))
            items = []
            for row in rows:
                subject = _clean(row.get("subject"), 120)
                value = _clean(row.get("value"), 400)
                if not value:
                    continue
                prefix = f"**{subject}**：" if subject and subject != value else ""
                updated = str(row.get("updated_at") or "")[:10]
                suffix = f"（{updated}）" if updated else ""
                items.append(f"- {prefix}{value}{suffix}")
            _render_group(lines, KIND_LABELS.get(kind, kind), items)

        if scope_impr:
            items = []
            for row in sorted(scope_impr, key=lambda r: str(r.get("display_name") or r.get("user_id") or "")):
                text = _clean(row.get("impression"), 400)
                if not text:
                    continue
                who = _clean(row.get("display_name") or row.get("user_id"), 60) or "某人"
                items.append(f"- **{who}**：{text}")
            _render_group(lines, "人物印象", items)

        if scope_lex:
            items = []
            for row in sorted(scope_lex, key=lambda r: str(r.get("term") or "")):
                term = _clean(row.get("term"), 80)
                meaning = _clean(row.get("meaning"), 200)
                if term and meaning:
                    items.append(f"- **{_clean(term, 80)}**：{meaning}")
            _render_group(lines, "群内黑话", items)

        if scope_styles:
            items = []
            for row in sorted(scope_styles, key=lambda r: str(r.get("situation") or "")):
                situation = _clean(row.get("situation"), 80)
                style = _clean(row.get("style"), 200)
                if style:
                    items.append(f"- {situation + ' → ' if situation else ''}{style}")
            _render_group(lines, "群说话风格", items)

    if not rendered_any:  # 只有头部、没有任何会话内容
        lines.append("（记忆库目前是空的。）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_if_changed(path: Path | str, text: str) -> bool:
    """内容与磁盘一致就不重写；返回是否真的写了。"""
    target = Path(path)
    try:
        if target.exists() and target.read_text(encoding="utf-8") == text:
            return False
    except Exception:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    return True


def snapshot_from_rows(rows: Mapping[str, Any]) -> str:
    """便捷入口：接受 memory_export 同构的表字典。"""
    return render(rows)
