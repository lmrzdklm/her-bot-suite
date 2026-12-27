"""召回使用回填（2026-12-27，借 bigeye recall_judge 的思路）。

判断「这一轮注入给模型的记忆，有没有在回复里被用出来」：
- 不叫主模型打分（主模型自己评自己会把「推对的」漂成「推讨喜的」），
  用回复文本与记忆片段切字符 3-gram 的重叠做近似判据；
- 只做记录（只追加日志/表），不改注入、不改排序、不改置信度；
- 宁漏勿假：片段至少要命中 min(3, 片段总 gram 数) 个 gram 才算用上。

环境变量开关：DSH_RECALL_USAGE=0 / off 关闭，默认开。
"""
from __future__ import annotations

import os
import re
from typing import Any

NGRAM = 3
MIN_SHARED = 3
_EXCERPT_CHARS = 80
_NORM_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def estimate_tokens(text: Any) -> int:
    """与 cost_control 归因同一口径的 token 估算（CJK≈0.6/字，ASCII≈0.25/字）。

    2026-12-27 借 Cortico「按来源分摊费用」：只用于把本轮注入的记忆按
    来源折算成估算 token，口径对齐 cost_control 的注入归因，便于互相对照。
    """
    s = str(text or "")
    if not s:
        return 0
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff" or "\u3000" <= c <= "\u303f")
    other = len(s) - cjk
    return max(1, int(cjk * 0.6 + other * 0.25))


def enabled() -> bool:
    return str(os.environ.get("DSH_RECALL_USAGE", "1")).strip().lower() not in (
        "0", "off", "false", "no")


def normalize(text: Any) -> str:
    return _NORM_RE.sub("", str(text or "").lower())


def ngrams(text: Any, n: int = NGRAM) -> set[str]:
    s = normalize(text)
    if len(s) < n:
        return set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def _add(items: list[dict[str, Any]], seen: set, source: str,
         ref_id: Any, text: Any) -> None:
    t = str(text or "").strip()
    if not t:
        return
    key = (source, str(ref_id or ""), t[:120])
    if key in seen:
        return
    seen.add(key)
    items.append({"source": source, "ref_id": str(ref_id or ""), "text": t})


def fragments_from_memory(mem: Any) -> list[dict[str, Any]]:
    """从本轮注入的 retrieved_memory（已解析的 dict）里抽可判定的片段。"""
    if not isinstance(mem, dict):
        return []
    items: list[dict[str, Any]] = []
    seen: set = set()
    for x in mem.get("memory_catalog") or []:
        if isinstance(x, dict):
            _add(items, seen, "catalog", x.get("entry_id") or x.get("memory_id"),
                 f"{x.get('subject', '')} {x.get('value', '')}")
    for x in mem.get("summary_memory") or []:
        if isinstance(x, dict):
            body = " ".join(str(x.get(k) or "") for k in
                            ("title", "header", "body", "topics"))
            _add(items, seen, "summary", x.get("summary_id"), body)
    for x in mem.get("memory_web") or []:
        if isinstance(x, dict):
            _add(items, seen, "web", x.get("via") or x.get("subject"),
                 f"{x.get('subject', '')} {x.get('value', '')}")
    for x in mem.get("semantic_hits") or []:
        if isinstance(x, dict):
            _add(items, seen, "semantic", x.get("subject"),
                 f"{x.get('subject', '')} {x.get('value', '')}")
    # 2026-12-27 小家联动：家事片段也参与"有没有被用上"的召回计分
    for x in mem.get("home_events") or []:
        if isinstance(x, dict):
            _add(items, seen, "home", x.get("topic") or x.get("ts"),
                 x.get("text") or "")
    for key, source in (("cue_prefetch", "cue"), ("story_recall", "story"),
                        ("current_index", "index")):
        val = mem.get(key)
        if isinstance(val, str) and val.strip():
            _add(items, seen, source, key, val)
    return items


def judge(reply: Any, fragments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对每个片段给出是否被用上的近似判定（不改任何东西，纯函数）。"""
    reply_s = str(reply or "")
    r = ngrams(reply_s)
    out: list[dict[str, Any]] = []
    for f in fragments or []:
        if not isinstance(f, dict):
            continue
        fg = ngrams(f.get("text"))
        if not fg:
            continue
        shared = len(fg & r)
        need = max(1, min(MIN_SHARED, len(fg)))
        used = shared >= need
        out.append({
            "source": str(f.get("source") or ""),
            "ref_id": str(f.get("ref_id") or ""),
            "fragment_grams": len(fg),
            "reply_grams": len(r),
            "shared_grams": shared,
            "used": bool(used),
            "reply_chars": len(reply_s),
            "fragment_tokens": estimate_tokens(f.get("text")),
            "reply_tokens": estimate_tokens(reply_s),
            "reply_excerpt": " ".join(reply_s.split())[:_EXCERPT_CHARS],
        })
    return out


def summary_line(judged: list[dict[str, Any]]) -> str:
    if not judged:
        return "注入=0"
    used = [x for x in judged if x["used"]]
    inj_t = sum(int(x.get("fragment_tokens") or 0) for x in judged)
    use_t = sum(int(x.get("fragment_tokens") or 0) for x in used)
    by_id = " ".join(
        "%s:%s(%d)" % (x["source"][:4], (x["ref_id"] or "-")[:12], x["shared_grams"])
        for x in used[:4])
    return "注入=%d(≈%dt) 用上=%d(≈%dt)%s" % (
        len(judged), inj_t, len(used), use_t,
        (" | " + by_id) if by_id else "")
