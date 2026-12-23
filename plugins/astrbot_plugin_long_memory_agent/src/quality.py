# -*- coding: utf-8 -*-
"""写入质量门 + 写入关系判定 + 偏好支持度（2026-11-29）。

参考 DSH-DSHAI v0.4.1 `packages/cognition/lib/memory/write.js`（MIT）的设计，
按我们这边的记忆结构（subject=标题 / value=正文）重写为 Python 纯函数。

三条一起，**只影响新写入，不改任何旧行的值**：

A 质量门：入池就打分。meta 记忆 / 太短 / 三连重复 / 近重复 → 降权或只存档。
   ≥60 正常；30–60 入库但召回降权（quality/100 乘算）；<30 不自动注入
   （仍能被工具/面板检索到，只是不占注入预算）。
B 偏好支持度：同一条偏好被再说一次，应该加强原来那条（support+1、confidence 微涨），
   而不是再堆一行重复记忆。
C 四态关系：duplicate（同一件事又写一遍 → 并进原行）/ update（同主题、且新内容里有
   「明确替换说法」→ 旧条标 superseded_by，**值不动**）/ contradict（同主题但否定相反
   → 两行都留，交给 conflicts.py 裁决）/ unrelated（正常新增）。

纯函数：不读库、不写盘、不调模型。
"""
from __future__ import annotations
from .common import normalize_text as normalize

import re
from typing import Any, Iterable, Mapping, Sequence

# ---- A 质量门 ----
QUALITY_NORMAL = 60
QUALITY_WEAK = 30

# 谈"记忆系统自己"的记忆没有陪伴价值，还容易在召回里自我循环。
_META_MEMORY = re.compile(
    r"记忆系统|记忆机制|元记忆|记忆库|召回|检索|抽取器|反思器|蒸馏|向量库|embedding|检索器|"
    r"long_memory|记忆插件",
    re.IGNORECASE,
)
# 标题自指重复前缀：X：X：……
_BAD_PREFIX = re.compile(r"^([^：:\s]{1,8})[：:]\s*\1[：:]")

# ---- A2 非答案/拒答（2026-12-13，借视频「DSH 眼睛+记忆」的污染教训）----
# 「无法回答 / 我不知道 / 没查到相关信息」不是记忆，是模型的失败态。
# 视频里早期 72 次测试有 29 次把这类文本写进记忆，之后每次召回都在自我循环。
# 只在正文很短时判（≤40 个有效字符），避免误伤「他说不知道怎么办，哭了很久」这种有内容的长句。
_REFUSAL = re.compile(
    r"(?:无法|不能|没法|不便)(?:回答|告知|提供|确定|判断|确认|查到|找到|回答你|给出)|"
    r"(?:我)?(?:不知道|不清楚|不了解|不确定)(?:这个|这些|答案|怎么|为何|为什么|原因)?(?:呢|啊|呀)?$|"
    r"(?:我)?(?:不知道|不清楚|不确定|没法确定|无法确定)(?:这个|这些|答案|怎么|为什么)?[，,。！!]?$|"
    r"(?:我)?(?:没有|没)(?:找到|查到|搜索到)(?:相关|任何)?(?:的)?(?:信息|资料|内容|记录)|"
    r"(?:查不到|找不到|搜不到)(?:相关|任何)?(?:的)?(?:信息|资料|内容|记录)|"
    r"(?:信息|资料|线索)(?:不足|不够)|"
    r"暂无(?:相关)?(?:信息|内容|资料)|"
    r"^抱歉[，,。！!]?$"
)
_REFUSAL_MAX_LEN = 40

# ---- C 关系判定 ----
_NEGATION = re.compile(r"不|没|别|未|无|禁止|不要|无需|不用|拒绝")
# 只收窄口径的"替换"说法："改"这个字太宽（"改一下""你改动了什么"都会误中）。
_REPLACES = re.compile(
    r"改成|改为|改到|改喝|改用|换用|换成|调整成|升级到|降级到|作废|废弃|取代|替换成|"
    r"不再|取消|停止使用|not anymore|switch(?:ed)? to|no longer",
    re.IGNORECASE,
)
# 只有"知识型"记忆才谈 duplicate/update/contradict；
# 流水账（topic/joke/task）是先后发生的事，不是"同一件事的新说法"。
KNOWLEDGE_KINDS = frozenset({"fact", "rule", "decision", "relationship"})

DUPLICATE_SIM = 0.85      # 正文相似到这个程度 = 同一件事又写一遍
SUBJECT_SIM = 0.80        # 标题（subject）像到 0.8 才谈 update/contradict
PREFERENCE_SIM = 0.72     # 偏好"同一件事"的阈值，比知识型宽（偏好本来就会换说法）

_PUNCT = re.compile(r"[\s，。；：、！？,.;:!?\"'“”‘’（）()【】\[\]…—\-~·]+")




def bigram_jaccard(a: Any, b: Any) -> float:
    """字符二元组 Jaccard：不依赖分词，中英文都能用。"""
    sa, sb = normalize(a), normalize(b)
    if len(sa) < 2 or len(sb) < 2:
        return 1.0 if sa == sb and sa else 0.0
    ga = {sa[i:i + 2] for i in range(len(sa) - 1)}
    gb = {sb[i:i + 2] for i in range(len(sb) - 1)}
    both = len(ga & gb)
    return both / (len(ga) + len(gb) - both) if both else 0.0


def trigram_repeat_ratio(text: Any) -> float:
    """三连字符最高频次 / 总三连数：识别复读、刷屏式的正文。"""
    s = re.sub(r"\s+", "", str(text or ""))
    if len(s) < 12:
        return 0.0
    grams: dict[str, int] = {}
    for i in range(len(s) - 2):
        g = s[i:i + 3]
        grams[g] = grams.get(g, 0) + 1
    return max(grams.values()) / max(1, len(s) - 2)


def has_negation(text: Any) -> bool:
    return bool(_NEGATION.search(str(text or "")))


def has_replacement_wording(text: Any) -> bool:
    return bool(_REPLACES.search(str(text or "")))


def is_non_answer(value: Any, subject: Any = "") -> bool:
    """正文是不是「拒答/失败态」而不是一条可用的记忆。

    只做窄口径判断：有效字符 ≤40 且命中拒答句式。宁可漏判，不误杀
    （误杀会丢真事，漏判只是多一条低分记忆，后者由 band/auto_inject 兜底）。
    """
    text = str(value or "").strip()
    if not text:
        return True
    if len(normalize(text)) > _REFUSAL_MAX_LEN:
        return False
    return bool(_REFUSAL.search(text))


def _row_get(row: Any, key: str, default: str = "") -> str:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        value = getattr(row, key, default)
    return str(value or default)


def _body(row: Any) -> str:
    return f"{_row_get(row, 'subject')} {_row_get(row, 'value')}"


def score_memory_quality(
    subject: str,
    value: str,
    kind: str = "",
    *,
    recent: Sequence[Any] = (),
) -> dict[str, Any]:
    """0–100 质量分。返回 {score, flags, band, auto_inject}。

    recent：同 kind 的既有条目（可传 dict 或行对象），用来抓"近重复"。
    """
    subject_text = str(subject or "")
    value_text = str(value or "")
    flags: list[str] = []
    score = 100

    if _META_MEMORY.search(f"{subject_text} {value_text}"):
        score -= 50
        flags.append("meta")
    if is_non_answer(value_text, subject_text):
        score -= 75
        flags.append("non_answer")
    if _BAD_PREFIX.match(subject_text):
        score -= 15
        flags.append("self_referential")
    if len(value_text.strip()) < 12:
        score -= 45
        flags.append("short_content")
    if trigram_repeat_ratio(value_text) > 0.35:
        score -= 50
        flags.append("repetitive")

    mine = normalize(f"{subject_text} {value_text}")
    for row in recent or ():
        if _row_get(row, "kind") and kind and _row_get(row, "kind") != kind:
            continue
        if _row_get(row, "status") == "invalid":
            continue
        if bigram_jaccard(mine, normalize(_body(row))) > DUPLICATE_SIM:
            score -= 70
            flags.append("duplicate")
            break

    score = max(0, min(100, score))
    band = "normal" if score >= QUALITY_NORMAL else "weak" if score >= QUALITY_WEAK else "archive"
    auto_inject = band != "archive" and "non_answer" not in flags
    return {"score": score, "flags": flags, "band": band, "auto_inject": auto_inject}


def classify_relation(
    subject: str,
    value: str,
    kind: str,
    candidates: Iterable[Any],
) -> dict[str, Any]:
    """判定新条目与既有条目的关系：duplicate / update / contradict / unrelated。

    返回 {relation, target(行对象或 None), similarity, skipped?}。
    """
    kind = str(kind or "").lower()
    if kind not in KNOWLEDGE_KINDS:
        return {"relation": "unrelated", "target": None, "similarity": 0.0,
                "skipped": "event-kind"}
    mine_subject = normalize(subject)
    mine_body = normalize(f"{subject} {value}")
    best: tuple[float, Any, float, float] | None = None
    for row in candidates or ():
        if _row_get(row, "status") == "invalid":
            continue
        if _row_get(row, "kind") != kind:
            continue
        target_subject = normalize(_row_get(row, "subject"))
        target_body = normalize(_body(row))
        subject_sim = bigram_jaccard(mine_subject, target_subject)
        body_sim = bigram_jaccard(mine_body, target_body)
        score = max(subject_sim, body_sim)
        if best is None or score > best[0]:
            best = (score, row, subject_sim, body_sim)
    if best is None:
        return {"relation": "unrelated", "target": None, "similarity": 0.0}

    _, row, subject_sim, body_sim = best
    if body_sim >= DUPLICATE_SIM:
        return {"relation": "duplicate", "target": row, "similarity": body_sim}
    if subject_sim >= SUBJECT_SIM:
        # 我们比原版多让一步：「明确替换说法」优先于「否定反转」。
        # 因为真实更新句常常两边都命中（"不再喝美式了"里有"不"也有"不再"），
        # 若先判否定，这类明确的更新会永远落进 contradict，旧值还会继续被当现况注入。
        if has_replacement_wording(f"{subject} {value}"):
            return {"relation": "update", "target": row, "similarity": subject_sim}
        flipped = has_negation(value) != has_negation(_row_get(row, "value"))
        if flipped:
            return {"relation": "contradict", "target": row, "similarity": subject_sim}
        # 标题像 ≠ 同一件事：没有明确替换说法就当成同标题下的另一条记录，不动旧行。
        return {"relation": "unrelated", "target": row, "similarity": subject_sim,
                "skipped": "no-replacement-wording"}
    return {"relation": "unrelated", "target": row, "similarity": best[0]}


def find_similar_preference(
    subject: str,
    value: str,
    candidates: Iterable[Any],
    *,
    threshold: float = PREFERENCE_SIM,
) -> Any | None:
    """找"同一件事"的既有偏好条目：标题高度重合，或标题+正文综合高度重合。"""
    target_subject = normalize(subject)
    target_value = normalize(value)
    best_score = 0.0
    best: Any | None = None
    for row in candidates or ():
        if _row_get(row, "status") == "invalid":
            continue
        if _row_get(row, "kind") != "preference":
            continue
        subject_sim = bigram_jaccard(target_subject, normalize(_row_get(row, "subject")))
        mixed = 0.5 * subject_sim + 0.5 * bigram_jaccard(target_value, normalize(_row_get(row, "value")))
        score = max(subject_sim, mixed)
        if score > best_score:
            best_score, best = score, row
    return best if best is not None and best_score >= threshold else None


def relation_verdict(relation: str) -> str:
    """关系 → claim_conflicts.verdict 用的字符串（审计用）。"""
    return relation if relation in {"duplicate", "update", "contradict"} else "unrelated"
