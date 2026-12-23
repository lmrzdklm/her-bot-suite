# -*- coding: utf-8 -*-
"""摘要 body 的紧凑文本格式（P0 第二期）· 2026-12-01

存进 summary_nodes.body 的不再是 JSON（L1 约 1.5~2.5K 字），而是人可读的紧凑文本
（约 300~500 字），JSON 里的 facts/decisions/tasks 直接变成带序号的 bullet。
省下的不只是存储：注入时不用 `body[:500]` 硬截 JSON 语法，`group_memory`/面板/记忆网
也都能直接读。

格式（唯一来源，压缩写入、注入渲染、记忆网解析都用它）：

    Source: b1400-b1419 (0.9K→0.1K tok, 20条). [原神、配队造价]
    - 风花问「五金20万吗」 (seq 1402)
    - 决定：选了去玩冰主；因为「应该断了主c的念头的」 (seq 1405-1418)
    - 待办：明天买猫粮
    Open objectives: 等主人起名字 (seq 1500) | 补完作业

向后兼容：老摘要 body 仍是 JSON，`parse()` 返回 None，调用方走各自的老路径。
"""
from __future__ import annotations

import json
import re

_TRIM_REFS = re.compile(r"\s*\(seq\s*[\d,\-]+\)\s*$")
_HEADER_PREFIX = "Source: "
_OBJ_PREFIX = "Open objectives: "


def looks_compact(body: str) -> bool:
    """是不是新格式的紧凑文本（老 JSON body 返回 False）。"""
    text = str(body or "").lstrip()
    if not text or text.startswith("{"):
        return False
    return text.startswith(_HEADER_PREFIX) or "\n- " in text


def render(header: str, facts=(), decisions=(), tasks=(), open_objectives=()) -> str:
    """把结构化字段渲染成紧凑文本（facts/decisions/tasks 每项一条 bullet）。"""
    lines: list[str] = []
    head = str(header or "").strip()
    if head:
        lines.append(head if head.startswith(_HEADER_PREFIX) else _HEADER_PREFIX + head)

    def _refs(entry: dict) -> str:
        refs = [r for r in (entry.get("refs") or []) if isinstance(r, int)]
        text = str(entry.get("text") or "")
        if not refs or "seq" in text:
            return ""
        return f" (seq {refs[0]})" if len(refs) == 1 else f" (seq {refs[0]}-{refs[-1]})"

    for entry in facts or ():
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        lines.append("- " + str(entry["text"]).strip() + _refs(entry))
    for entry in decisions or ():
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        text = str(entry["text"]).strip()
        because = str(entry.get("because") or "").strip()
        if because.startswith("因为"):
            because = because[2:].lstrip("：: ")
        if because:
            text = f"{text}；因为{because}"
        lines.append("- 决定：" + text + _refs(entry))
    for entry in tasks or ():
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        lines.append("- 待办：" + str(entry["text"]).strip() + _refs(entry))
    objectives = []
    for entry in (open_objectives or ()):
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        objectives.append(str(entry["text"]).strip() + _refs(entry))
    if objectives:
        lines.append(_OBJ_PREFIX + " | ".join(objectives[:5]))
    return "\n".join(lines)


def parse(body: str) -> dict | None:
    """紧凑文本 → {header, facts, decisions, tasks, open_objectives}；不是新格式返回 None。"""
    text = str(body or "")
    if not looks_compact(text):
        return None
    header = ""
    facts: list[str] = []
    decisions: list[str] = []
    tasks: list[str] = []
    objectives: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(_HEADER_PREFIX) and not header:
            header = line
        elif line.startswith(_OBJ_PREFIX):
            objectives = [x.strip() for x in line[len(_OBJ_PREFIX):].split(" | ") if x.strip()]
        elif line.startswith("- 决定："):
            body_text = _TRIM_REFS.sub("", line[len("- 决定："):]).strip()
            if body_text:
                decisions.append(body_text)
        elif line.startswith("- 待办："):
            body_text = _TRIM_REFS.sub("", line[len("- 待办："):]).strip()
            if body_text:
                tasks.append(body_text)
        elif line.startswith("- "):
            body_text = _TRIM_REFS.sub("", line[2:]).strip()
            if body_text:
                facts.append(body_text)
    return {"header": header, "facts": facts, "decisions": decisions,
            "tasks": tasks, "open_objectives": objectives}


def items(body: str) -> list[tuple[str, str]]:
    """记忆网用：[(类别, 文本)]；新格式解析文本，老 JSON 返回空（由调用方走 JSON 路径）。"""
    parsed = parse(body)
    if parsed is None:
        return []
    out: list[tuple[str, str]] = []
    for kind, values in (("fact", parsed["facts"]), ("decision", parsed["decisions"]),
                         ("task", parsed["tasks"]),
                         ("task", parsed["open_objectives"])):
        for value in values:
            out.append((kind, value))
    return out


def header_of(body: str) -> str:
    """取摘要头（新格式第一行；老格式空）。"""
    parsed = parse(body)
    return parsed["header"] if parsed else ""


def objectives_of(body: str) -> list[str]:
    parsed = parse(body)
    return parsed["open_objectives"] if parsed else []


def json_items(body: str) -> list[tuple[str, str]]:
    """兼容：老 JSON body 里取出要点（供记忆网在新旧混存时统一处理）。"""
    try:
        data = json.loads(str(body or ""))
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    out: list[tuple[str, str]] = []
    for kind, key in (("fact", "facts"), ("decision", "decisions"),
                      ("task", "tasks"), ("question", "open_questions"),
                      ("conflict", "conflicts")):
        for item in data.get(key) or ():
            if isinstance(item, dict):
                for name in ("text", "fact", "decision", "task", "value",
                             "summary", "detail", "question", "conflict"):
                    value = item.get(name)
                    if isinstance(value, str) and value.strip():
                        out.append((kind, value.strip()))
                        break
            elif isinstance(item, (str, int, float)):
                out.append((kind, str(item).strip()))
    return out
