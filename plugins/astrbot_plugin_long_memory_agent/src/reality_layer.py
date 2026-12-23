"""现实层（2026-12-22 借佳佳海马体）：把记忆分成 事实/发言/假设/虚构。

- 数据层字段 truth/reality；默认影子（log）只打日志，不改写库、不改注入；
- on 模式：假设/虚构的新写入若本来要 active，则降为 candidate（must_remember 除外），
  检索时 fiction/hypothesis 不自动注入。
- 判定不看"谁说的"就完事，参考成熟做法：有落地证据优先算事实，其次看假设壳、
  虚构自声明，最后才按普通发言算。
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Sequence

REALITY_LAYERS = ("fact", "speech", "hypothesis", "fiction")
REALITY_LABELS = {
    "fact": "事实",
    "speech": "发言",
    "hypothesis": "假设",
    "fiction": "虚构",
}
REALITY_RANK = {"fact": 4, "speech": 3, "hypothesis": 2, "fiction": 1}

FICTION_PAT = re.compile(
    r"虚构剧情|勿作现实记录|本场景为虚构|剧本|角色扮演|故事里|小说里|设定里|假装|扮演")
HYPOTHETICAL_PAT = re.compile(
    r"如果|要是|假如|万一|或许|也许|要不要|是否|会不会|可能|大概|估计|没准|打算|应该可以|猜想")
APPLIED_PAT = re.compile(
    r"已应用|已确认|已验证|实测|跑通|改好|修好|已上线|已生效|确实(?:发生|是)|验证过")


def normalize_text(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def classify(
    text: Any,
    *,
    source_type: str = "",
    source_kind: str = "",
    has_action: bool = False,
    explicit: str = "",
) -> str:
    """返回 fact/speech/hypothesis/fiction；任何异常都不抛。"""
    try:
        given = str(explicit or "").strip().lower()
        if given in REALITY_LAYERS:
            return given
        if has_action:
            return "fact"
        body = normalize_text(text)
        if FICTION_PAT.search(body):
            return "fiction"
        st = str(source_type or "").strip().lower()
        sk = str(source_kind or "").strip().lower()
        if st == "inferred":
            return "hypothesis"
        if HYPOTHETICAL_PAT.search(body):
            return "hypothesis"
        if APPLIED_PAT.search(body):
            return "fact"
        if sk in ("assistant", "assistant_inferred", "model", "bot", "self"):
            return "speech"
        return "speech"
    except Exception:
        return "speech"


def advice_for(proposal: Mapping[str, Any], *, source_kind: str = "") -> dict[str, Any]:
    """写入前的纯判定建议，不写库。"""
    text = " ".join([
        str(proposal.get("subject", "") or ""),
        str(proposal.get("value", "") or ""),
    ])
    explicit = str(proposal.get("reality") or proposal.get("reality_layer") or "")
    has_action = bool(proposal.get("has_action") or proposal.get("applied"))
    reality = classify(
        text,
        source_type=str(proposal.get("source_type", "observed") or "observed"),
        source_kind=source_kind,
        has_action=has_action,
        explicit=explicit,
    )
    would_downgrade = reality in ("hypothesis", "fiction")
    return {
        "reality": reality,
        "label": REALITY_LABELS.get(reality, reality),
        "would_downgrade": would_downgrade,
    }


def distribution(rows: Sequence[Any]) -> str:
    """影子日志用：按现实层统计条数。"""
    counts: Counter[str] = Counter()
    for row in rows or ():
        try:
            val = str(getattr(row, "reality", "") or "").strip().lower()
        except Exception:
            val = ""
        counts[val or "unknown"] += 1
    return " ".join("%s=%d" % (k, counts[k]) for k in
                    ("fact", "speech", "hypothesis", "fiction", "unknown")
                    if counts.get(k))


def keep_for_injection(rows: Sequence[Any]) -> list[Any]:
    """on 模式：只注入事实/发言（以及未打标的老数据）。"""
    kept = []
    for row in rows or ():
        val = str(getattr(row, "reality", "") or "").strip().lower()
        if val in ("hypothesis", "fiction"):
            continue
        kept.append(row)
    return kept
