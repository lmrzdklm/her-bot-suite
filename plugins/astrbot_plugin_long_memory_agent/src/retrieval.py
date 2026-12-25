from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

try:
    from astrbot.api import logger
except Exception:  # 隔离单测时没有 astrbot 也能导入
    import logging
    logger = logging.getLogger(__name__)

from .models import SearchHit, StoredMessage
from . import retrieval_gate as _gate
from .storage import Storage, _escape_like, _limit
from .vector_codec import cosine_scores as _cosine_scores, unpack as _unpack_vector
from . import zh_segment
from . import prefilter
from . import entity_index as _entities
from . import memory_utility as _utility


class EmbeddingAdapter(Protocol):
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


@dataclass(slots=True)
class RankedId:
    item_id: str
    score: float


class RetrievalService:
    def __init__(self, storage: Storage, embedding: EmbeddingAdapter | Callable[[Sequence[str]], Awaitable[Sequence[Sequence[float]]]] | None = None, embedding_model: str = "default") -> None:
        self.storage = storage
        self.embedding = embedding
        self.embedding_model = embedding_model

    async def recent(self, scope_id: str, limit: int = 30, before_seq: int | None = None, include_events: bool = False) -> list[StoredMessage]:
        return await self.storage.recent_messages(scope_id, limit, before_seq, include_events=include_events)

    async def by_ids(self, scope_id: str, message_ids: Sequence[str], limit: int = 8) -> list[StoredMessage]:
        return await self.storage.get_messages(scope_id, message_ids, limit)

    async def range_read(self, scope_id: str, start_seq: int, end_seq: int,
                        limit: int = 24) -> list[StoredMessage]:
        """按 scope_seq 闭区间读原文（摘要里 `range:[start,end]` 指针的展开入口）。"""
        return await self.storage.messages_in_range(scope_id, start_seq, end_seq, limit)


    async def window(self, scope_id: str, start: str, end: str, limit: int = 40) -> list[SearchHit]:
        """按时间窗取原始消息（时间轴回想用）。start/end 是 UTC ISO 串。"""
        rows = await self.storage._fetchall(
            "SELECT mi.message_id,mi.upstream_message_id,mr.revision_id,mr.sender_id,"
            "mr.sender_name,mr.occurred_at,mr.text FROM message_current mc "
            "JOIN message_identities mi ON mi.message_id=mc.message_id "
            "JOIN message_revisions mr ON mr.revision_id=mc.revision_id "
            "WHERE mi.scope_id=? AND mc.is_deleted=0 AND mr.occurred_at>=? "
            "AND mr.occurred_at<=? ORDER BY mr.occurred_at DESC LIMIT ?",
            (scope_id, start, end, _limit(limit, 80)))
        rows = list(reversed(rows))
        return [SearchHit(str(row["message_id"]), str(row["revision_id"]), scope_id,
                          str(row["sender_id"]), str(row["sender_name"]),
                          str(row["occurred_at"]), _snippet(str(row["text"]), ""),
                          1.0 / (index + 1), str(row["upstream_message_id"]))
                for index, row in enumerate(rows)]

    async def context(self, scope_id: str, message_id: str, radius: int = 5) -> list[StoredMessage]:
        return await self.storage.chat_context(scope_id, message_id, radius)

    async def search(self, scope_id: str | Sequence[str], query: str, limit: int = 20, sender_id: str | None = None, start: str | None = None, end: str | None = None, semantic: bool = False, semantic_min_score: float | None = None, speaker_id: str | None = None, speaker_name: str | None = None, now: Any = None, prefilter_mode: str | None = None) -> list[SearchHit]:
        query = query.strip()[:512]
        if not query:
            return []
        scopes = tuple(dict.fromkeys([scope_id] if isinstance(scope_id, str) else [s for s in scope_id if s]))
        if not scopes:
            return []
        # 检索前一致性闸（2026-12-19 借 AgentSoul）：索引行数 vs 现行行数，只打日志
        try:
            for _s in scopes:
                _rows = await self.storage._fetchall(
                    "SELECT (SELECT COUNT(*) FROM message_fts f JOIN message_identities mi "
                    "ON mi.message_id=f.message_id WHERE mi.scope_id=?) AS idx, "
                    "(SELECT COUNT(*) FROM message_current mc JOIN message_identities mi "
                    "ON mi.message_id=mc.message_id WHERE mi.scope_id=?) AS cur", (_s, _s))
                if _rows:
                    _chk = _gate.check_index(_rows[0]["idx"], _rows[0]["cur"])
                    if not _chk["ok"]:
                        logger.info("长程记忆：检索前一致性闸 索引=%d 现行=%d 差=%d（影子，不拦）",
                                    _chk["index"], _chk["current"], _chk["delta"])
        except Exception:
            pass
        _pre_mode = prefilter_mode
        if _pre_mode is None:
            try:
                from .config import prefilter_options as _pre_opts
                _pre_mode = _pre_opts()
            except Exception:
                _pre_mode = "off"

        async def _finish(candidates: list[SearchHit]) -> list[SearchHit]:
            kept = (await self._verify_hits(candidates))[: _limit(limit, 50)]
            if _pre_mode not in ("log", "on"):
                return kept
            try:
                out, info = prefilter.rerank(
                    kept, query, speaker_id=speaker_id or "",
                    speaker_name=speaker_name or "", now=now, mode=_pre_mode)
                logger.info("长程记忆：前置过滤 %s intent=%s changed=%d/%d top=%s",
                            "生效" if _pre_mode == "on" else "shadow",
                            info["intent"], info["changed"], info["total"],
                            str(info["new_top"])[:8])
                return out
            except Exception:
                return kept

        lexical = await self._lexical(scopes, query, min(_limit(limit, 50) * 3, 100), sender_id, start, end)
        # 2026-12-26 混合召回（借 Mem0）：除了原文关键词命中，也查记忆目录
        # (catalog_entries) 的标题/内容命中，并把它的证据消息挂回来；实体命中
        # 只作为候选池内的加分，不单独决定召回。
        try:
            catalog_hits = await self._catalog_hits(
                scopes, query, min(_limit(limit, 50) * 3, 100), sender_id, start, end)
        except Exception:
            catalog_hits = []
        if catalog_hits:
            lexical = _merge_catalog_hits(catalog_hits, lexical)
        if not semantic or self.embedding is None:
            return await _finish(lexical)
        # 2026-12-22 自适应证据路由（借 33 席记忆横评「向量悖论」）：
        # 词法/原文已有命中就直接跳过向量，别让稠密向量永远吐前 K 条、
        # 淹没「词法零命中」的诚实拒答信号；词法零命中才走语义，且要过绝对分闸。
        if lexical:
            logger.info("长程记忆：证据路由 词法优先 lex=%d（跳过向量）", len(lexical))
            return await _finish(lexical[: _limit(limit, 50)])
        try:
            semantic_hits = await self._semantic(scopes, query, min(_limit(limit, 50) * 4, 100), sender_id, start, end)
            floor = 0.0 if semantic_min_score is None else float(semantic_min_score)
            if floor > 0:
                semantic_hits = [h for h in semantic_hits if float(h.score or 0.0) >= floor]
            if not semantic_hits:
                logger.info("长程记忆：证据路由 拒答（词法0 语义未过闸 floor=%.2f）", floor)
                return []
            # Mem0 混合打分：语义先出候选池(topK×4)，关键词/实体命中只在池内加分。
            semantic_hits = _boost_semantic_pool(semantic_hits, query)
            logger.info("长程记忆：证据路由 语义兜底 lex=0 sem=%d floor=%.2f", len(semantic_hits), floor)
            return await _finish(semantic_hits[: _limit(limit, 50)])
        except Exception:
            return await _finish(lexical[: _limit(limit, 50)])

    async def _catalog_hits(self, scopes: Sequence[str], query: str, limit: int,
                            sender_id: str | None, start: str | None,
                            end: str | None) -> list[SearchHit]:
        """记忆目录(catalog)命中 → 证据消息。关键词/实体在候选池内打分。"""
        terms = _keyword_terms(query)
        if not terms:
            return []
        marks = ",".join("?" for _ in scopes)
        like_terms = [t for t in terms[:12] if t]
        if not like_terms:
            return []
        like_clauses = " OR ".join(
            "(subject LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\')" for _ in like_terms)
        like_args: list[str] = []
        for term in like_terms:
            pattern = "%" + _escape_like(term) + "%"
            like_args.extend([pattern, pattern])
        rows = await self.storage._fetchall(
            "SELECT entry_id,subject,value,evidence_json,scope_id,updated_at,recall_count "
            "FROM catalog_entries WHERE scope_id IN (" + marks + ") "
            "AND status IN ('active','cold') AND (" + like_clauses + ") "
            "ORDER BY updated_at DESC LIMIT 200", (*scopes, *like_args))
        if not rows:
            return []
        lowered = [t.casefold() for t in terms]
        util_map: dict[str, dict] = {}
        pinned_ids: set[str] = set()
        try:
            entry_ids = [str(r["entry_id"]) for r in rows]
            util_map = await self.storage.memory_utility_map(entry_ids)
            pinned_ids = await self.storage.pinned_entry_ids(entry_ids)
        except Exception:
            util_map, pinned_ids = {}, set()
        scored: list[tuple[float, Any]] = []
        for row in rows:
            text = "%s %s" % (row["subject"] or "", row["value"] or "")
            folded = text.casefold()
            keyword = sum(
                len(t) + (1.0 if len(t) >= 3 else 0.0)
                for t in lowered if t and t in folded)
            entity = _entities.bonus(query, text)
            total = keyword + entity * 2.0
            if total <= 0:
                continue
            try:
                eid = str(row["entry_id"])
                total += _utility.utility_bonus(util_map.get(eid))
                if eid in pinned_ids:
                    total += 0.8
            except Exception:
                pass
            scored.append((total, row))
        if not scored:
            return []
        scored.sort(key=lambda item: -item[0])
        wanted: list[str] = []
        score_by_mid: dict[str, float] = {}
        for total, row in scored[: max(limit * 2, 20)]:
            try:
                evidence = json.loads(row["evidence_json"] or "[]")
            except Exception:
                evidence = []
            if not isinstance(evidence, list):
                continue
            for mid in evidence:
                mid = str(mid or "")
                if mid and mid not in score_by_mid:
                    wanted.append(mid)
                    score_by_mid[mid] = float(total)
        if not wanted:
            return []
        filters = ["mi.scope_id IN (" + marks + ")", "mc.is_deleted=0"]
        args: list[Any] = [*scopes]
        if sender_id:
            filters.append("mr.sender_id=?")
            args.append(sender_id)
        if start:
            filters.append("mr.occurred_at>=?")
            args.append(start)
        if end:
            filters.append("mr.occurred_at<=?")
            args.append(end)
        id_marks = ",".join("?" for _ in wanted)
        msg_rows = await self.storage._fetchall(
            "SELECT mi.message_id,mi.upstream_message_id,mr.revision_id,mr.sender_id,"
            "mr.sender_name,mr.occurred_at,mr.text FROM message_current mc "
            "JOIN message_identities mi ON mi.message_id=mc.message_id "
            "JOIN message_revisions mr ON mr.revision_id=mc.revision_id "
            "WHERE mc.message_id IN (" + id_marks + ") AND " + " AND ".join(filters),
            (*wanted, *args))
        if not msg_rows:
            return []
        top_total = max(score_by_mid.values()) or 1.0
        hits: list[SearchHit] = []
        snip_query = terms[0] if terms else query
        for row in msg_rows:
            mid = str(row["message_id"])
            rel = score_by_mid.get(mid, 0.0) / top_total
            hits.append(SearchHit(
                mid, str(row["revision_id"]), "",
                str(row["sender_id"]), str(row["sender_name"]),
                str(row["occurred_at"]), _snippet(str(row["text"]), snip_query),
                0.6 + 0.4 * rel, str(row["upstream_message_id"] or "")))
        hits.sort(key=lambda h: (-h.score, h.message_id))
        try:
            scope_rows = await self.storage._fetchall(
                "SELECT message_id,scope_id FROM message_identities WHERE message_id IN ("
                + id_marks + ")", tuple(wanted))
            scope_map = {str(r["message_id"]): str(r["scope_id"]) for r in scope_rows}
            for hit in hits:
                hit.scope_id = scope_map.get(hit.message_id, hit.scope_id)
        except Exception:
            pass
        return hits[: max(limit, 1)]

    async def _verify_hits(self, hits: list[SearchHit]) -> list[SearchHit]:
        """命中回查：按 message_id 对现行 revision，漂移的丢掉。"""
        if not hits:
            return hits
        try:
            ids = list({h.message_id for h in hits if h.message_id})
            if not ids:
                return hits
            marks = ",".join("?" for _ in ids)
            rows = await self.storage._fetchall(
                "SELECT message_id,revision_id FROM message_current WHERE message_id IN (%s)" % marks, tuple(ids))
            cur = {str(r["message_id"]): str(r["revision_id"]) for r in rows}
            kept, dropped = _gate.verify_hits(hits, cur)
            if dropped:
                logger.info("长程记忆：命中回查 保留=%d 丢弃=%d（原文已变/不在现行）", len(kept), len(dropped))
            return kept
        except Exception:
            return hits

    async def index_embedding(self, scope_id: str, message: StoredMessage) -> bool:
        if message.scope_id != scope_id:
            raise ValueError("message does not belong to scope")
        if self.embedding is None:
            return False
        vectors = await self._embed([message.text])
        if not vectors or not vectors[0]:
            return False
        await self.storage.save_embedding(scope_id, message.message_id, self.embedding_model, vectors[0])
        return True

    async def _lexical(self, scope_id: str | Sequence[str], query: str, limit: int, sender_id: str | None, start: str | None, end: str | None) -> list[SearchHit]:
        hits = await self._lexical_once(scope_id, query, limit, sender_id, start, end)
        if hits:
            return hits
        # 2026-12-16（借 agy-memo-brain 的拼写容错）：正常搜不到时，只改 ASCII 小词再试一次。
        try:
            from .fuzzy_search import ascii_tokens, collect_vocab, correct_query
            if not ascii_tokens(query):
                return hits
            scopes = tuple(dict.fromkeys([scope_id] if isinstance(scope_id, str) else [s for s in scope_id if s]))
            if not scopes:
                return hits
            marks = ",".join("?" for _ in scopes)
            vocab_texts: list[str] = []
            try:
                rows = await self.storage._fetchall(
                    f"SELECT subject,value FROM catalog_entries WHERE scope_id IN ({marks}) LIMIT 2000",
                    scopes)
                for row in rows:
                    vocab_texts.extend([str(row["subject"] or ""), str(row["value"] or "")])
            except Exception:
                pass
            try:
                rows = await self.storage._fetchall(
                    "SELECT mr.text FROM message_current mc"
                    " JOIN message_identities mi ON mi.message_id=mc.message_id"
                    " JOIN message_revisions mr ON mr.revision_id=mc.revision_id"
                    f" WHERE mi.scope_id IN ({marks}) AND mc.is_deleted=0"
                    " ORDER BY mc.scope_seq DESC LIMIT 600", scopes)
                for row in rows:
                    vocab_texts.append(str(row["text"] or ""))
            except Exception:
                pass
            vocab = collect_vocab(vocab_texts, limit=6000)
            fixed, changes = correct_query(query, vocab)
            if not changes or fixed == query:
                return hits
            retry = await self._lexical_once(scope_id, fixed, limit, sender_id, start, end)
            if retry:
                logger.info("长程记忆：检索拼写容错 %s → %s",
                            "；".join(f"{a}→{b}" for a, b in changes)[:120], int(len(retry)))
            return retry
        except Exception:
            return hits

    async def _lexical_once(self, scope_id: str | Sequence[str], query: str, limit: int, sender_id: str | None, start: str | None, end: str | None) -> list[SearchHit]:
        scopes = tuple(dict.fromkeys([scope_id] if isinstance(scope_id, str) else [s for s in scope_id if s]))
        filters, args = [f"mi.scope_id IN ({','.join('?' for _ in scopes)})", "mc.is_deleted=0"], [*scopes]
        if sender_id:
            filters.append("mr.sender_id=?")
            args.append(sender_id)
        if start:
            filters.append("mr.occurred_at>=?")
            args.append(start)
        if end:
            filters.append("mr.occurred_at<=?")
            args.append(end)
        where = " AND ".join(filters)
        rows = []
        terms = _keyword_terms(query)
        # 2026-12-26 中文自切词（借鲸梦）：含汉字的查询不走 FTS5（它把整段汉字当一个
        # token，还留着「你还记得」这类虚词），改用自切词后的内容块/二元组走 LIKE，
        # 再按「命中词长度之和」打分排序；纯英文/数字查询维持原 FTS5 路径。
        cjk = zh_segment.has_cjk(query)
        if self.storage.fts5_available and not cjk:
            tokens = _fts_query(query)
            if tokens:
                sql = "SELECT mi.message_id,mi.upstream_message_id,mr.revision_id,mr.sender_id,mr.sender_name,mr.occurred_at,mr.text,bm25(message_fts) AS rank FROM message_fts JOIN message_identities mi ON mi.message_id=message_fts.message_id JOIN message_current mc ON mc.message_id=mi.message_id JOIN message_revisions mr ON mr.revision_id=mc.revision_id WHERE message_fts MATCH ? AND " + where + " ORDER BY rank LIMIT ?"
                try:
                    rows = await self.storage._fetchall(sql, (tokens, *args, limit))
                except Exception:
                    rows = []
        if not rows:
            patterns = ["%" + _escape_like(token) + "%" for token in terms]
            if not patterns:
                return []
            clauses = " OR ".join("mr.text LIKE ? ESCAPE '\\'" for _ in patterns)
            sql = "SELECT mi.message_id,mi.upstream_message_id,mr.revision_id,mr.sender_id,mr.sender_name,mr.occurred_at,mr.text,mc.scope_seq AS scope_seq,0.0 AS rank FROM message_current mc JOIN message_identities mi ON mi.message_id=mc.message_id JOIN message_revisions mr ON mr.revision_id=mc.revision_id WHERE " + where + " AND (" + clauses + ") ORDER BY mc.scope_seq DESC LIMIT ?"
            rows = await self.storage._fetchall(sql, (*args, *patterns, max(limit * 6, 120)))
            rows = _rank_like_rows(rows, terms, query)[:limit]
        snip_query = terms[0] if terms else query
        return [SearchHit(str(row["message_id"]), str(row["revision_id"]), scope_id, str(row["sender_id"]), str(row["sender_name"]), str(row["occurred_at"]), _snippet(str(row["text"]), snip_query), 1.0 / (index + 1), str(row["upstream_message_id"])) for index, row in enumerate(rows)]

    async def _semantic(self, scope_id: str | Sequence[str], query: str, limit: int, sender_id: str | None, start: str | None, end: str | None) -> list[SearchHit]:
        scopes = tuple(dict.fromkeys([scope_id] if isinstance(scope_id, str) else [s for s in scope_id if s]))
        vectors = await self._embed([query])
        if not vectors or not vectors[0]:
            return []
        target = [float(x) for x in vectors[0]]
        conditions, args = [f"e.scope_id IN ({','.join('?' for _ in scopes)})", "e.owner_type='message'", "e.model=?", "mc.is_deleted=0"], [*scopes, self.embedding_model]
        if sender_id:
            conditions.append("mr.sender_id=?")
            args.append(sender_id)
        if start:
            conditions.append("mr.occurred_at>=?")
            args.append(start)
        if end:
            conditions.append("mr.occurred_at<=?")
            args.append(end)
        rows = await self.storage._fetchall("SELECT e.owner_id AS message_id,e.scope_id AS hit_scope,e.dimensions,e.vector_json,mr.revision_id,mr.sender_id,mr.sender_name,mr.occurred_at,mr.text FROM embeddings e JOIN message_identities mi ON mi.message_id=e.owner_id AND mi.scope_id=e.scope_id JOIN message_current mc ON mc.message_id=mi.message_id JOIN message_revisions mr ON mr.revision_id=mc.revision_id WHERE " + " AND ".join(conditions), args)
        scores = _cosine_scores(target, [row["vector_json"] for row in rows])
        scored = [(score, row) for score, row in zip(scores, rows) if score == score]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [SearchHit(str(row["message_id"]), str(row["revision_id"]), str(row["hit_scope"]), str(row["sender_id"]), str(row["sender_name"]), str(row["occurred_at"]), _snippet(str(row["text"]), query), score, str(row["message_id"])) for score, row in scored[:limit]]

    async def _embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if self.embedding is None:
            return []
        method = getattr(self.embedding, "embed", None)
        return await method(texts) if method else await self.embedding(texts)  # type: ignore[misc]


def reciprocal_rank_fusion(rankings: Sequence[Sequence[RankedId]], k: int = 60) -> list[RankedId]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item.item_id] = scores.get(item.item_id, 0.0) + 1.0 / (k + rank)
    return [RankedId(item_id, score) for item_id, score in sorted(scores.items(), key=lambda item: (-item[1], item[0]))]


def _fts_query(query: str) -> str:
    cleaned = query.replace('"', " ").strip()
    if not cleaned:
        return ""
    tokens = [part for part in cleaned.split() if part]
    return " AND ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens[:20])


def _keyword_terms(query: str) -> list[str]:
    """检索词：中文自切词（内容块 + 二元组），英文/数字按词。"""
    return zh_segment.terms(query, max_terms=20)


def _rank_like_rows(rows, terms: Sequence[str], query: str):
    """LIKE 候选按命中质量排序：命中的词越长/越多越靠前，实体命中加分，同分按新旧。"""
    lowered = [t.casefold() for t in terms if t]
    full = str(query or "").casefold()

    def _score(row) -> float:
        text = str(row["text"] or "").casefold()
        if not text:
            return 0.0
        score = 0.0
        for term in lowered:
            if term and term in text:
                score += len(term) + (1.0 if len(term) >= 3 else 0.0)
        if full and full in text:
            score += len(full) * 0.5
        score += _entities.bonus(query, text)
        return score

    scored = [(_score(row), int(row["scope_seq"] or 0), index, row)
              for index, row in enumerate(rows)]
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [item[3] for item in scored]


def _merge_catalog_hits(catalog_hits: Sequence[SearchHit],
                        lexical_hits: Sequence[SearchHit]) -> list[SearchHit]:
    """合并记忆目录命中与原文关键词命中：目录命中优先，原文命中按名次衰减。"""
    seen: set[str] = set()
    merged: list[SearchHit] = []
    for hit in catalog_hits:
        if hit.message_id in seen:
            continue
        seen.add(hit.message_id)
        merged.append(hit)
    for index, hit in enumerate(lexical_hits):
        if hit.message_id in seen:
            continue
        seen.add(hit.message_id)
        merged.append(SearchHit(
            hit.message_id, hit.revision_id, hit.scope_id, hit.sender_id,
            hit.sender_name, hit.occurred_at, hit.snippet,
            min(0.55, 0.55 / (index + 1)), hit.upstream_message_id))
    merged.sort(key=lambda h: -float(h.score or 0.0))
    return merged


def _boost_semantic_pool(hits: Sequence[SearchHit], query: str) -> list[SearchHit]:
    """语义候选池内做关键词 + 实体加分再排序（不改原始召回阈值）。"""
    terms = _keyword_terms(query)
    lowered = [t.casefold() for t in terms if t]

    def _total(hit: SearchHit) -> float:
        text = str(hit.snippet or "").casefold()
        keyword = sum(
            len(t) + (1.0 if len(t) >= 3 else 0.0)
            for t in lowered if t and t in text) / 10.0
        entity = _entities.bonus(query, text) / 10.0
        return float(hit.score or 0.0) + keyword + entity

    out = [SearchHit(
        hit.message_id, hit.revision_id, hit.scope_id, hit.sender_id,
        hit.sender_name, hit.occurred_at, hit.snippet,
        _total(hit), hit.upstream_message_id) for hit in hits]
    out.sort(key=lambda h: -h.score)
    return out


def _snippet(text: str, query: str, width: int = 240) -> str:
    index = text.casefold().find(query.casefold())
    start = max(index - width // 3, 0) if index >= 0 else 0
    value = text[start:start + width]
    return ("…" if start else "") + value + ("…" if start + width < len(text) else "")


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    denominator = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(x * x for x in right))
    return dot / denominator if denominator else 0.0
