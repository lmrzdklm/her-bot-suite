# -*- coding: utf-8 -*-
"""记忆守卫：召回闸 + 写入脱敏 + 受众隔离 + 写入日上限。

来源与取舍（2026-12-03）：照 `feiyu-memgate`（肥鱼记忆网关）的机制移植，但**不装网关**。
它的每一条线上问题，我们这边都踩过同类：

- 召回把太多不相干内容塞进提示词 → `gate_hits()`：绝对分数线 + 相对分数线 +
  近重复去重 + 新旧优先 + 字符预算（对应它的 recall_stage：min_score / relative_score /
  dedupe / newer_first / budget / drop_oversize）。
- 私聊里记下的事在群里被想起来 → 受众隔离：群会话不得收到私聊来源的记忆
  （对应它的 record_audience / 受众比客户端窄就不交付）。
- 密钥、登录短链被写进记忆又被读出来 → `scrub_secrets()`：写入前先脱敏
  （对应它的 write_guard:redact + redactor:secrets）。
- 群成员刷写入把存储灌满 → `daily_cap_reached()`：按会话的写入日上限
  （对应它的 write_guard:daily_cap）。

本模块只用标准库、不碰数据库、不 import 插件其它模块——方便单测和两端同步。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

# ---------------------------------------------------------------- 默认参数
MIN_SCORE = 0.60          # 绝对分数线：实测对的命中 0.7+、错的 0.4~0.5（沿用 2026-11-11 口径）
REL_RATIO = 0.75          # 相对分数线：低于本轮最高分 × 0.75 的直接丢
HIT_LIMIT = 5             # 语义命中最多交几条
HIT_CHAR_BUDGET = 1200    # 语义命中正文合计字符预算
DAILY_WRITE_CAP = 20      # 每个会话每天最多人工 remember 几次（自动摘要不占这个额度）

# ---------------------------------------------------------------- 脱敏
# 只挡「一旦进库、以后会被反复读出来」的凭据与登录链接；普通手机号/数字不碰，免误伤。
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("qq-login-link", re.compile(r"https?://txz\.qq\.com/p\?k=[A-Za-z0-9*_\-]+", re.I)),
    ("qq-sms-link", re.compile(r"https?://ti\.qq\.com/safe/tools/captcha/[^\s\"'<>]+", re.I)),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("bearer", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.I)),
    ("pem-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("ssh-pubkey", re.compile(r"\bssh-(?:rsa|ed25519)\s+[A-Za-z0-9+/=]{40,}")),
    ("url-secret", re.compile(r"(?i)(?:[?&](?:token|key|secret|password|passwd|pwd|auth|code)=)[^\s&\"'<>]{8,}")),
)

# 去重归一化：去掉空格、标点、emoji、CQ 码与常见虚词，只留汉字/字母/数字。
_CQ_RE = re.compile(r"\[CQ:[^\]]*\]")
_URL_RE = re.compile(r"https?://\S+")
_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def scrub_secrets(text: Any) -> tuple[str, list[str]]:
    """把凭据/登录短链替换成占位符。返回 (清洗后文本, 命中类型列表)。"""
    raw = str(text or "")
    if not raw:
        return "", []
    hits: list[str] = []
    out = raw
    for name, pattern in _SECRET_PATTERNS:
        out, count = pattern.subn(f"[已脱敏:{name}]", out)
        if count:
            hits.extend([name] * count)
    return out, hits


def normalize_text(text: Any) -> str:
    """近重复判定用的归一化：去 CQ 码/URL/空白/标点，转小写。"""
    raw = _CQ_RE.sub(" ", str(text or ""))
    raw = _URL_RE.sub(" ", raw)
    raw = _STRIP_RE.sub("", raw)
    return raw.lower()[:600]


def near_dup_key(item: Mapping[str, Any]) -> str:
    """一条记忆的「近重复」指纹：分词后主体 + 内容一起算。"""
    subject = normalize_text(item.get("subject", ""))
    value = normalize_text(item.get("value", ""))
    return hashlib.md5((subject + "|" + value).encode("utf-8")).hexdigest()


def _score(item: Mapping[str, Any]) -> float:
    try:
        return float(item.get("score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _updated(item: Mapping[str, Any]) -> str:
    return str(item.get("updated_at") or "")


def _is_private_scope(scope_id: Any, private_scope_ids: Iterable[str]) -> bool:
    sid = str(scope_id or "")
    return bool(sid) and sid in set(private_scope_ids or ())


def gate_hits(
    hits: Sequence[Mapping[str, Any]],
    *,
    is_private_client: bool = True,
    private_scope_ids: Iterable[str] = (),
    min_score: float = MIN_SCORE,
    rel_ratio: float = REL_RATIO,
    limit: int = HIT_LIMIT,
    char_budget: int = HIT_CHAR_BUDGET,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """召回闸：把候选记忆筛成「值得交给模型」的一小撮。

    顺序：绝对分数线 → 受众隔离 → 相对分数线 → 近重复去重（留分高的）→
    新旧优先排序 → 条数/字符预算截断。
    返回 (保留列表, 统计)；统计只用于日志，不参与逻辑。
    """
    rows = [dict(h) for h in (hits or []) if isinstance(h, Mapping)]
    stats: dict[str, Any] = {"candidates": len(rows)}
    # ① 绝对分数线
    scored = [h for h in rows if _score(h) >= min_score]
    stats["low_score"] = len(rows) - len(scored)
    # ② 受众隔离：群会话不交付私聊来源的记忆
    if not is_private_client:
        n_before = len(scored)
        scored = [h for h in scored
                  if not _is_private_scope(h.get("scope_id"), private_scope_ids)]
        stats["audience"] = n_before - len(scored)
    # ③ 相对分数线：以本轮最高分为基准
    if scored and rel_ratio > 0:
        top = max(_score(h) for h in scored)
        floor = max(min_score, top * float(rel_ratio))
        n_before = len(scored)
        scored = [h for h in scored if _score(h) >= floor]
        stats["rel_score"] = n_before - len(scored)
        stats["floor"] = round(floor, 4)
    # ④ 近重复去重（保留分高的；同分留更新的）
    scored.sort(key=lambda h: (_score(h), _updated(h)), reverse=True)
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for hit in scored:
        key = near_dup_key(hit)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(hit)
    stats["dup"] = len(scored) - len(deduped)
    # ⑤ 新旧优先：分数相同（半年内）时新的排前面
    deduped.sort(key=lambda h: (_score(h), _updated(h)), reverse=True)
    # ⑥ 条数 + 字符预算
    kept: list[dict[str, Any]] = []
    used = 0
    for hit in deduped:
        if len(kept) >= max(1, int(limit)):
            break
        cost = len(str(hit.get("subject") or "")) + len(str(hit.get("value") or ""))
        if kept and used + cost > char_budget:
            stats["oversize"] = int(stats.get("oversize", 0)) + 1
            continue
        kept.append(hit)
        used += cost
    stats["kept"] = len(kept)
    stats["chars"] = used
    stats["top"] = round(_score(kept[0]), 4) if kept else 0.0
    return kept, stats


def daily_cap_reached(today_count: int, cap: int = DAILY_WRITE_CAP) -> bool:
    """写入日上限：到顶就拒绝（返回 True）。"""
    try:
        return int(today_count) >= max(1, int(cap))
    except (TypeError, ValueError):
        return False


def day_start_iso(now: datetime | None = None) -> str:
    """今天 00:00 的 ISO 时间（UTC，用于按 created_at 计数）。"""
    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0).isoformat()
