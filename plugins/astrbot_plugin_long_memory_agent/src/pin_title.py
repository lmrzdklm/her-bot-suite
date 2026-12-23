# -*- coding: utf-8 -*-
"""钉子（2026-12-11，借《如何让你的AI变成人》第 7 期）：降权但不删，只留标题。

讲者做法：积分掉到 0 也不删条目，只保留标题——"记一辈子，但记不清细节"。
我们的对应：catalog_entries 衰减后变成 status='cold'（body 还在、auto_inject=0），
但自动注入只认 status='active'，于是这条记忆在上下文里彻底消失。
钉子 = 冷条目在注入里留一行标题，正文永远不露。

纯函数：不碰 DB、不碰 prompt、不改排序。影子期只统计"若开，会多几行/几个字"。
回滚：配置 pin_title_shadow_enabled=false / pin_title_enabled=false（默认只影子）。
"""
from __future__ import annotations
from .common import to_num as _num

import re
from collections.abc import Mapping, Sequence

PROTECT_KINDS = ("relationship", "rule", "decision", "conflict")  # 不该彻底消失的板块
PER_KIND = 3          # 每个板块最多留几个标题
TOTAL = 12            # 总上限（宁可少露，不撑预算）
TITLE_MAX = 40        # 单条标题最多多少字
MIN_IMPORTANCE = 0.7  # 重要度门槛（现行归档规则下冷条目都是 0.5，留作将来失效保护）
MIN_RECALL = 2        # 或：被想起过这么多次
SUFFIX = "（细节已冷）"




def one_line(text, width: int = TITLE_MAX) -> str:
    """标题压成一行：去换行/多余空白，超长截断加省略号。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if width > 0 and len(s) > width:
        s = s[: max(1, width - 1)].rstrip() + "…"
    return s


def is_candidate(entry: Mapping) -> bool:
    """冷条目里"值得留一个标题"的：标题非空 + （属于保护板块 或 够重要 或 被想起过）。

    12-11 实测：现行 ``archive_stale_catalog_entries`` 只冷化「importance<=0.6 且
    recall=0 且 reinforce=0」的条目，所以线上 2678 条冷条目的 importance 全是 0.5、
    recall 全是 0——单靠重要度/想起次数永远判不出钉子。真正该留标题的是**板块**：
    关系 / 规则 / 决定 / 冲突这几类即使冷了也不该在上下文里彻底消失。
    重要度/想起次数留在判据里当失效保护（归档规则将来放宽时自动生效）。
    """
    if not one_line(entry.get("subject"), 0):
        return False
    status = str(entry.get("status", "cold") or "cold")
    if status != "cold":
        return False
    if str(entry.get("kind") or "") in PROTECT_KINDS:
        return True
    return (_num(entry.get("importance"), 0.0) >= MIN_IMPORTANCE
            or _num(entry.get("recall_count"), 0.0) >= MIN_RECALL)


def _rank(entry: Mapping):
    # 越重要越靠前；同分看被想起次数；再同分按标题稳定排序
    return (-_num(entry.get("importance"), 0.0),
            -_num(entry.get("recall_count"), 0.0),
            one_line(entry.get("subject"), 0))


def select_pins(entries: Sequence[Mapping], per_kind: int = PER_KIND,
                total: int = TOTAL) -> tuple[list[dict], dict]:
    """纯函数：候选 → 实际要留的标题行 + 影子统计。

    返回 (picked, stats)：
      picked 每条 {kind, subject, line}
      stats  {raw, picked, chars, by_kind, examples}
    """
    per_kind = max(1, int(per_kind or PER_KIND))
    total = max(1, int(total or TOTAL))
    cands = [e for e in (entries or []) if is_candidate(e)]
    by_kind: dict[str, list[Mapping]] = {}
    for e in cands:
        kind = str(e.get("kind") or "fact")
        by_kind.setdefault(kind, []).append(e)
    picked: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for kind in sorted(by_kind):
        rows = sorted(by_kind[kind], key=_rank)[:per_kind]
        for e in rows:
            subject = one_line(e.get("subject"))
            key = (kind, subject.lower())
            if key in seen:  # 同板块同标题只留一行（线上确实有重复条）
                continue
            seen.add(key)
            picked.append({"kind": kind, "subject": subject,
                           "line": "· [%s] %s%s" % (kind, subject, SUFFIX)})
    picked = picked[:total]
    stats = {
        "raw": len(cands),
        "picked": len(picked),
        "chars": sum(len(p["line"]) for p in picked),
        "by_kind": {k: len(v) for k, v in sorted(by_kind.items())},
        "examples": [p["line"] for p in picked[:3]],
    }
    return picked, stats


def render_block(picked: Sequence[Mapping]) -> str:
    """真注入时的整块文本（开启版才用；影子期不调用）。"""
    lines = [str(p.get("line", "")).strip() for p in (picked or [])]
    lines = [x for x in lines if x]
    if not lines:
        return ""
    return "【只剩标题的旧事（细节已冷）】\n" + "\n".join(lines)


def shadow_summary(stats: Mapping) -> str:
    """一行日志：候选多少、取了几条、多少钱的字、板块分布、例子。"""
    try:
        by_kind = ",".join("%s:%d" % (k, int(v))
                           for k, v in dict(stats.get("by_kind") or {}).items())
        examples = " | ".join(str(x) for x in (stats.get("examples") or []))
        return ("候选=%d 保留=%d 字数=%d 板块=%s%s" % (
            int(stats.get("raw", 0)), int(stats.get("picked", 0)),
            int(stats.get("chars", 0)), by_kind or "无",
            (" | " + examples) if examples else "")).strip()
    except Exception:  # 影子日志绝不影响注入
        return "统计失败"
