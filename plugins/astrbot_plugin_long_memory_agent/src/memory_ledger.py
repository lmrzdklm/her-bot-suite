from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from . import conflicts, quality as quality_mod
from . import reality_layer as _reality
from .models import CatalogEntry, utc_now
from .storage import Storage, _json, _limit

logger = logging.getLogger(__name__)

_ALLOWED_KINDS = {"fact", "preference", "relationship", "rule", "decision", "task", "conflict", "topic", "joke"}
# 2026-12-03 晋升护栏（审计 §2.4「无证据不得 ACTIVE」）：新增 candidate——
# 低置信的推测/转述先落候选区，不进自动注入（catalog(auto_inject_only=True) 靠 auto_inject=0 过滤）。
_ALLOWED_STATUS = {"active", "candidate", "disputed", "superseded", "resolved", "invalid"}
# 2026-12-01（借 ai-brain-library / 世界树「可封存不删除」）：状态 → 排序权重。
# 现有词表 5 个值（active/disputed/superseded/resolved/invalid），另预留 ai-brain 的
# stale/sealed/quarantined（现在没人写，先认出来）。**当前只影子打日志，不参与排序**。
_STATUS_WEIGHTS = {
    "active": 1.0,
    "resolved": 1.0,
    "disputed": 0.5,
    "superseded": 0.25,
    "invalid": 0.0,
    "stale": 0.25,
    "sealed": 0.0,
    "quarantined": 0.0,
}
NEUTRAL_STATUS_WEIGHT = 1.0  # 未知/空状态：老数据不降权（宁可少扣，不可误扣）


def status_weight(status: Any) -> float:
    """一条记忆的「状态权重」：0 = 不该出现在注入里，1 = 正常。

    未知值一律 1.0，避免新状态词悄悄把老数据扣掉。纯函数，无副作用。
    """
    if not status:
        return NEUTRAL_STATUS_WEIGHT
    key = str(status).strip().lower()
    if not key:
        return NEUTRAL_STATUS_WEIGHT
    return _STATUS_WEIGHTS.get(key, NEUTRAL_STATUS_WEIGHT)


def status_shadow_notes(rows: Sequence[Any]) -> tuple[list[str], list[str]]:
    """影子统计：(会被跳过(权重0)的 subject, 会被降权的 subject)。只读，不排序。"""
    dropped: list[str] = []
    demoted: list[str] = []
    for row in rows or ():
        try:
            raw = row["status"]
        except (KeyError, IndexError, TypeError):
            raw = None
        weight = status_weight(raw)
        try:
            subject = str(row["subject"] or "")[:16]
        except (KeyError, IndexError, TypeError):
            subject = ""
        if weight <= 0:
            dropped.append("%s(%s)" % (subject, str(raw or "?")))
        elif weight < 1:
            demoted.append("%s(%s)" % (subject, str(raw or "?")))
    return dropped, demoted
# ---- 证据分层（2026-12-01，借 astrbot_plugin_human_like_memory 的「怎么知道的」）----
# 我们已经把 source_type 存进 memory_items（observed=他原话直接说的 / relayed=转述别人 /
# inferred=你自己归纳的），但一直没拿它参与排序。分档权重参考对方实现（亲历 1.0 / 转述 0.45 /
# 推测 0.4）做了保守版：**当前只影子打日志，不改排序**，先观察 top 分布再定是否生效。
# 落点见 notes/学习-human-like三件套-20261201.md「值得借的机制 #1」。
EVIDENCE_KIND_WEIGHTS = {"observed": 1.0, "relayed": 0.7, "inferred": 0.5}
NEUTRAL_EVIDENCE_WEIGHT = 1.0   # 未知/空 source_type：老数据不降权


def evidence_kind_weight(source_type: Any) -> float:
    """一条记忆的「认知来源」权重（纯函数，无副作用）。"""
    if not source_type:
        return NEUTRAL_EVIDENCE_WEIGHT
    key = str(source_type).strip().lower()
    if not key:
        return NEUTRAL_EVIDENCE_WEIGHT
    return EVIDENCE_KIND_WEIGHTS.get(key, NEUTRAL_EVIDENCE_WEIGHT)


def evidence_shadow_note(rows: Sequence[Any], source_map: Mapping[str, str],
                         order_before: Sequence[str]) -> str:
    """影子统计：按认知来源加权后，top 顺序会怎么变。返回一行人话（没变化返回空）。"""
    counts: dict[str, int] = {}
    demoted: list[str] = []
    for row in rows or ():
        try:
            source = str(source_map.get(str(row["memory_id"]), "") or "").strip().lower()
        except (KeyError, IndexError, TypeError):
            source = ""
        counts[source or "unknown"] = counts.get(source or "unknown", 0) + 1
        if evidence_kind_weight(source) < 1.0:
            try:
                demoted.append(str(row["subject"] or "")[:12])
            except (KeyError, IndexError, TypeError):
                demoted.append("?")
    if not demoted:
        return ""
    dist = " ".join("%s=%d" % (name, counts[name])
                    for name in ("observed", "relayed", "inferred", "unknown")
                    if counts.get(name))
    return "证据分层影子（未生效）%s；本会降权 %d 条%s" % (
        dist, len(demoted), "：" + "、".join(demoted[:5]) if demoted else "")


# ④ 判据留档的规则版本号：改了"怎么判断真事/玩笑/约定"的规则就 +1，便于回溯
NATURE_VERSION = "nature-v1-20261128"


def evidence_score(count: int) -> float:
    """证据分四档，借 dsh-mnemosyne retrieval/scoring.py:44 evidence_score。

    0 条 0.35（留底分，不归零）、1 条 0.55、2 条 0.75、3+ 条 1.0。
    """
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return 0.35
    if n == 1:
        return 0.55
    if n == 2:
        return 0.75
    return 1.0


def evidence_factor(count: int) -> float:
    """证据分 → 排序乘数（0.6~1.0）。证据少降权但绝不踢出注入。"""
    return 0.6 + 0.4 * evidence_score(count)


class MemoryLedger:
    """Validates and persists LLM memory proposals; proposals never write unchecked."""

    def __init__(self, storage: Storage, promotion_guard: str = "log",
                 promotion_min_confidence: float = 0.55) -> None:
        self.storage = storage
        # 2026-12-03 晋升护栏（审计 §2.4）：低置信的推测/转述不直接 active。
        # off=不介入；log=只打日志、行为不变；on=写 status="candidate" + auto_inject=0。
        self.promotion_guard = str(promotion_guard or "off").strip().lower()
        try:
            self.promotion_min_confidence = float(promotion_min_confidence)
        except (TypeError, ValueError):
            self.promotion_min_confidence = 0.55
        self._extra_ready = False
        self._schema_lock = asyncio.Lock()

    def _promotion_decision(self, status: str, source_type: str,
                            confidence: float) -> tuple[bool, str]:
        """要不要把这条新记忆降级为 candidate：只看「推测/转述类 + 低置信 + 原本想 active」。

        纯判定，不写库；任何异常都返回 (False, "") = 保持旧行为。
        """
        try:
            if self.promotion_guard not in ("log", "on"):
                return False, ""
            if str(status).strip().lower() != "active":
                return False, ""
            if str(source_type).strip().lower() not in ("inferred", "relayed"):
                return False, ""
            if float(confidence) >= float(self.promotion_min_confidence):
                return False, ""
            return True, "猜测类(%s)置信 %.2f<%.2f" % (
                source_type, float(confidence), float(self.promotion_min_confidence))
        except Exception:  # 护栏判定失败＝不降级，绝不打断写入
            return False, ""

    async def apply_proposal(self, scope_id: str, proposal: Mapping[str, Any], idempotency_key: str | None = None, occurred_at: str = "") -> CatalogEntry:
        kind = str(proposal.get("kind", "")).strip().lower()
        subject = str(proposal.get("subject", "")).strip()[:256]
        value = str(proposal.get("value", "")).strip()[:8000]
        status = str(proposal.get("status", "active")).strip().lower()
        evidence = list(dict.fromkeys(str(x) for x in proposal.get("evidence_ids", []) if str(x)))[:32]
        if kind not in _ALLOWED_KINDS or not subject or not value:
            raise ValueError("proposal requires an allowed kind, subject, and value")
        if status not in _ALLOWED_STATUS:
            raise ValueError("invalid memory status")
        try:
            confidence = min(max(float(proposal.get("confidence", 0.5)), 0.0), 1.0)
        except (TypeError, ValueError) as error:
            raise ValueError("confidence must be numeric") from error
        if not evidence:
            raise ValueError("memory proposal requires evidence")
        # 2026-12-03 易变信息黑名单（catalog 侧，借 sytori）：这里只记日志不拒写——
        # 审批通道（/longmem review）依赖返回值，拒写会让它崩；摘要写入侧的 block 才真拦。
        try:
            _vol = self.storage.volatile_check(subject, value)
            if _vol:
                logger.info("长程记忆：易变信息（catalog 仅记录，keyword=%s）%s | %s",
                            _vol, str(scope_id)[:8], subject[:30])
        except Exception:
            pass
        await self.storage._validate_owned(scope_id, "message_identities", "message_id", evidence)
        # 2026-12-24 主人规则：对话频率少的人，有关 TA 的记忆不记（兜底闸，覆盖摘要压缩等自动写入）。
        try:
            from .low_freq_gate import block_reason as _lf_block
            _lf_reason = await _lf_block(self.storage, subject=subject, value=value,
                                         evidence_ids=evidence)
        except Exception as _lf_err:
            logger.info("长程记忆：低频闸检查异常，按原行为放行：%s", str(_lf_err)[:120])
            _lf_reason = ""
        if _lf_reason:
            logger.info("长程记忆：低频对话者记忆不记，拒绝落库（%s）| %s|%s",
                        _lf_reason, str(subject)[:24], kind)
            raise ValueError("低频对话者记忆不记：" + _lf_reason)
        # 2026-12-03 晋升护栏（审计 §2.4）：先定来源与是否降级，再走质量门/合并。
        # log 模式只打日志、status 不变；on 模式 status 改 candidate 并跳过合并（不污染既有 active 行）。
        source_type = str(proposal.get("source_type", "observed")).strip().lower()
        if source_type not in ("observed", "relayed", "inferred"):
            source_type = "observed"
        # 2026-12-16 来源细分（借 dsh-memu-memory）：区分用户说的/助手自己说的/转述/推断；
        # 一条记忆必须说得清是谁说的，不能把 bot 自己的承诺写成用户事实。
        source_kind = await self._resolve_source_kind(
            scope_id, evidence, source_type, proposal.get("source_kind"))
        # 2026-12-22 现实层（借佳佳海马体）：影子默认，只打日志；on 才改状态。
        try:
            from .config import hippocampus_options as _hippo_opts
            _reality_mode, _topic_mode = _hippo_opts()
        except Exception:
            _reality_mode, _topic_mode = "log", "log"
        _reality_advice = _reality.advice_for(proposal, source_kind=source_kind)
        _reality_layer = _reality_advice["reality"]
        if _reality_mode in ("log", "on"):
            logger.info("长程记忆：现实层 %s（%s）/ %s|%s",
                        _reality_layer, _reality_advice["label"],
                        str(subject)[:24], kind)
            if _reality_mode == "on" and _reality_advice["would_downgrade"] \
                    and status == "active":
                status = "candidate"
                logger.info("长程记忆：现实层门控 → candidate（%s）%s|%s",
                            _reality_layer, str(subject)[:24], kind)
        # 重要记忆（must_remember）：必须有理由与来源（evidence 必填），只标记不删。
        must_remember = bool(proposal.get("must_remember"))
        if must_remember and not str(proposal.get("nature_reason", "") or "").strip():
            logger.info("长程记忆：must_remember 缺理由，按普通记忆处理 | %s", str(subject)[:30])
            must_remember = False
        layer = "must_remember" if must_remember else ""
        _promote, _promote_reason = self._promotion_decision(status, source_type, confidence)
        if _promote:
            if self.promotion_guard == "on":
                status = "candidate"
                logger.info("长程记忆：晋升护栏 candidate（conf=%.2f source=%s）%s|%s",
                            confidence, source_type, str(subject)[:24], kind)
            else:
                logger.info("长程记忆：晋升护栏 candidate（conf=%.2f source=%s，log 模式不降级）%s|%s",
                            confidence, source_type, str(subject)[:24], kind)
        await self._ensure_extra_columns()
        db = self.storage._conn()
        async with self.storage._write_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                existing = await self.storage._fetchone("SELECT memory_id FROM memory_items WHERE scope_id=? AND idempotency_key=?", (scope_id, idempotency_key)) if idempotency_key else None
                if existing:
                    await db.rollback()
                    found = await self.get(scope_id, str(existing["memory_id"]))
                    if found is None:
                        raise RuntimeError("memory projection missing")
                    return found

                # 2026-11-29（学 DSH-DSHAI，见 src/quality.py）：写入质量门 + 关系判定 + 偏好支持度。
                # 只影响这次新写入；命中合并/支持时**不新增行、不改旧值**。
                # 2026-12-03：candidate 行不参与合并/取代（避免低置信推测借「重复」抬进 active 条）。
                candidates = [] if status == "candidate" else await self.storage._fetchall(
                    "SELECT entry_id,memory_id,kind,subject,value,confidence,status,evidence_json,"
                    "COALESCE(support,1) AS support FROM catalog_entries"
                    " WHERE scope_id=? AND kind=? AND status='active'"
                    " AND COALESCE(superseded_by,'')=''", (scope_id, kind))
                quality = quality_mod.score_memory_quality(subject, value, kind, recent=candidates)
                # 2026-12-13（借视频「DSH 眼睛+记忆」的写入污染教训）：拒答/失败态不进热记忆。
                # 只降成 candidate（仍留档、可被工具翻出来），不硬删——误判时要能回查。
                if "non_answer" in quality["flags"] and status == "active":
                    status = "candidate"
                    logger.info("长程记忆：非答案→candidate（%s）%s|%s",
                                ",".join(quality["flags"]), str(subject)[:24], kind)
                # 2026-12-16（借 dsh-memu-memory）：与旧记忆真值矛盾时先挂起，等裁决；
                # 不进自动注入，也不覆盖旧值。must_remember 是主人明确要记的，不挂起。
                _pending_review = False
                if status == "active" and not must_remember and kind != "preference":
                    try:
                        _old_rows = await self.storage._fetchall(
                            "SELECT entry_id, value FROM catalog_entries"
                            " WHERE scope_id=? AND subject=? AND kind=? AND status='active'"
                            " AND COALESCE(superseded_by,'')=''",
                            (scope_id, subject, kind))
                        _hits = conflicts.detect_conflict(subject, kind, value, _old_rows)
                        if any(str(h.get("verdict")) == "contradiction" for h in _hits):
                            status = "disputed"
                            _pending_review = True
                            logger.info("长程记忆：矛盾待裁决→disputed（不进注入）%s|%s",
                                        str(subject)[:30], kind)
                    except Exception as _err:
                        logger.warning("长程记忆：冲突预判失败（按原行为落库）：%s", str(_err)[:100])
                # 2026-12-14（借叶の尘「偏好 vs 承诺」）：写入分类影子，只打日志，不改 kind/状态。
                try:
                    from . import commitment as _commit
                    if _commit.ENABLED:
                        _adv = _commit.advice_for(kind, subject, value)
                        if _adv != "ok":
                            logger.info("长程记忆：写入分类影子(%s) kind=%s | %s ← %s",
                                        _adv, kind, str(subject)[:24], str(value)[:36])
                except Exception:
                    pass
                relation_verdict, supersedes_id, merged = "unrelated", "", None
                if kind == "preference":
                    hit = quality_mod.find_similar_preference(subject, value, candidates)
                    if hit is not None:
                        merged = await self._merge_existing(hit, evidence=evidence,
                                                            confidence=confidence, preference=True)
                        relation_verdict = "preference-support"
                else:
                    verdict = quality_mod.classify_relation(subject, value, kind, candidates)
                    relation_verdict = verdict["relation"]
                    if relation_verdict == "duplicate" and verdict["target"] is not None:
                        merged = await self._merge_existing(verdict["target"], evidence=evidence,
                                                            confidence=confidence)
                    elif relation_verdict == "update" and verdict["target"] is not None:
                        supersedes_id = str(verdict["target"]["entry_id"])
                if merged is not None:
                    await db.commit()
                    merged_entry, tag = merged
                    logger.info("长程记忆：%s→%s|%s（support=%d）", tag,
                                str(subject)[:30], kind, merged_entry["support"])
                    found = await self.get(scope_id, str(merged_entry["memory_id"]))
                    if found is None:
                        raise RuntimeError("memory projection missing")
                    return found

                memory_id, revision_id, entry_id, now = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex, utc_now()
                # 同 store_summary：条目时间用「内容发生时间」而不是「写入时间」，
                # 否则导入的老记录会被当成刚记下的新事。
                happened_at = str(occurred_at or "").strip() or now
                # source_type 已在上面（晋升护栏判定处）归一化，这里直接沿用。
                # ④ 判据留档：为什么判成这样、谁判的、按哪版规则。没给就自动补一条可审的说明。
                nature_reason = str(proposal.get("nature_reason", "") or "").strip()[:600]
                if not nature_reason:
                    nature_reason = ("依据 %d 条消息证据（%s）；置信度 %.2f；来源 %s"
                                     % (len(evidence), "/".join(evidence[:3]), confidence, source_type))
                nature_by = str(proposal.get("nature_by", "") or "").strip()[:80] or "agent"
                nature_ver = str(proposal.get("nature_ver", "") or "").strip()[:80] or NATURE_VERSION
                await db.execute(
                    "INSERT INTO memory_items(memory_id, scope_id, kind, subject, status, confidence,"
                    " current_revision_id, idempotency_key, created_at, updated_at, source_type,"
                    " source_kind)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (memory_id, scope_id, kind, subject, status, confidence, revision_id,
                     idempotency_key, happened_at, happened_at, source_type, source_kind))
                await db.execute("INSERT INTO memory_revisions VALUES(?,?,?,?,?,?)", (revision_id, memory_id, 1, value, "create", happened_at))
                await db.executemany("INSERT INTO memory_evidence VALUES(?,?)", [(memory_id, item) for item in evidence])
                await db.execute(
                    "INSERT INTO catalog_entries(entry_id,memory_id,scope_id,kind,subject,value,"
                    "status,confidence,evidence_json,updated_at,importance,nature_reason,"
                    "nature_by,nature_ver,quality,quality_band,quality_flags,auto_inject,"
                    "support,last_confirmed_at,relation,supersedes,source_kind,layer,reality)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (entry_id, memory_id, scope_id, kind, subject, value, status, confidence,
                     _json(evidence), happened_at,
                     (1.0 if must_remember else confidence), nature_reason, nature_by,
                     nature_ver, int(quality["score"]), str(quality["band"]),
                     ",".join(quality["flags"]),
                     (0 if status in ("candidate", "disputed")
                      else (1 if quality["auto_inject"] else 0)),
                     1, happened_at, relation_verdict, supersedes_id, source_kind, layer,
                     _reality_layer))
                if supersedes_id:
                    # C：update 只加「旧条被谁取代」的标注，旧条的值/状态一律不动。
                    await db.execute("UPDATE catalog_entries SET superseded_by=? WHERE entry_id=?",
                                     (entry_id, supersedes_id))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        # D（2026-11-28）：同键矛盾只产裁决记录，绝不改旧值。失败不影响落库。
        await self._record_conflicts(scope_id, kind, subject, value, entry_id)
        if relation_verdict in ("update", "duplicate", "contradict"):
            await self._record_relation(scope_id, kind, subject, value, entry_id,
                                        supersedes_id, relation_verdict, quality)
        if quality["band"] == "archive":
            logger.info("长程记忆：质量门=存档（%s，分 %d）%s|%s",
                        ",".join(quality["flags"]) or "低分", quality["score"],
                        str(subject)[:24], kind)
        return CatalogEntry(entry_id, memory_id, scope_id, kind, subject, value, status, confidence, evidence, now,
                            source_kind=source_kind, layer=layer)

    async def _merge_existing(self, target: Any, *, evidence: Sequence[str],
                              confidence: float, preference: bool = False):
        """重复/偏好支持：并进既有条目（support+1、confidence 微涨、证据合并），不新增行。"""
        entry_id = str(target["entry_id"])
        try:
            old_evidence = list(json.loads(str(target["evidence_json"] or "[]")))
        except Exception:
            old_evidence = []
        merged_evidence = list(dict.fromkeys([*old_evidence, *evidence]))[:32]
        try:
            old_confidence = float(target["confidence"] or 0.0)
        except (TypeError, ValueError):
            old_confidence = 0.0
        if preference:
            new_confidence = min(0.98, max(old_confidence, float(confidence)) + 0.05)
            tag = "偏好支持度"
        else:
            new_confidence = min(0.98, old_confidence + 0.03)
            tag = "重复合并"
        try:
            old_support = int(target["support"] or 1)
        except (TypeError, ValueError):
            old_support = 1
        now = utc_now()
        await self.storage._conn().execute(
            "UPDATE catalog_entries SET confidence=?, support=?, evidence_json=?,"
            " last_confirmed_at=?, updated_at=? WHERE entry_id=?",
            (round(new_confidence, 4), old_support + 1, _json(merged_evidence),
             now, now, entry_id))
        return {"entry_id": entry_id, "memory_id": str(target["memory_id"]),
                "support": old_support + 1}, tag

    async def _record_relation(self, scope_id: str, kind: str, subject: str, value: str,
                               entry_id: str, supersedes_id: str, relation: str,
                               quality: Mapping[str, Any]) -> None:
        """关系审计：写进 claim_conflicts（verdict=update/duplicate/contradict），不动旧值。"""
        try:
            db = self.storage._conn()
            async with self.storage._write_lock:
                await db.execute(conflicts.CONFLICT_DDL)
                await db.execute(conflicts.CONFLICT_INDEX_DDL)
                await db.execute(
                    "INSERT INTO claim_conflicts(scope_id,subject,predicate_kind,"
                    "old_entry_id,old_value,new_value,verdict,reason_code,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (scope_id, str(subject)[:200], str(kind),
                     supersedes_id or None, "", str(value)[:400], relation,
                     "quality:" + (",".join(quality.get("flags") or []) or "ok"), utc_now()))
                await db.commit()
        except Exception as error:  # noqa: BLE001
            logger.warning("长程记忆：关系审计失败（不影响落库）：%s", str(error)[:120])

    async def _ensure_extra_columns(self) -> None:
        """懒迁移：catalog_entries 加质量门/支持度/取代关系列（只加列，不改旧数据）。"""
        if self._extra_ready:
            return
        async with self._schema_lock:
            if self._extra_ready:
                return
            rows = await self.storage._fetchall("PRAGMA table_info(catalog_entries)")
            have = {str(row["name"]) for row in rows}
            wanted = {
                "quality": "INTEGER NOT NULL DEFAULT 0",
                "quality_band": "TEXT NOT NULL DEFAULT ''",
                "quality_flags": "TEXT NOT NULL DEFAULT ''",
                "auto_inject": "INTEGER NOT NULL DEFAULT 1",
                "support": "INTEGER NOT NULL DEFAULT 1",
                "last_confirmed_at": "TEXT NOT NULL DEFAULT ''",
                "relation": "TEXT NOT NULL DEFAULT ''",
                "supersedes": "TEXT NOT NULL DEFAULT ''",
                "superseded_by": "TEXT NOT NULL DEFAULT ''",
                # 2026-12-14 有效期四态（借 DSH-DSHAI validity.js）：闭区间，空串=不限制
                "valid_from": "TEXT NOT NULL DEFAULT ''",
                "valid_until": "TEXT NOT NULL DEFAULT ''",
                # 2026-12-16 来源细分 / 重要记忆层（借 dsh-memu-memory）
                "source_kind": "TEXT NOT NULL DEFAULT 'observed'",
                "layer": "TEXT NOT NULL DEFAULT ''",
                # 2026-12-22 现实层（借佳佳海马体）：事实/发言/假设/虚构；老行为空串
                "reality": "TEXT NOT NULL DEFAULT ''",
            }
            db = self.storage._conn()
            async with self.storage._write_lock:
                for name, ddl in wanted.items():
                    if name in have:
                        continue
                    await db.execute(f"ALTER TABLE catalog_entries ADD COLUMN {name} {ddl}")
                await db.commit()
            async with self.storage._write_lock:
                _mi = await self.storage._fetchall("PRAGMA table_info(memory_items)")
                if "source_kind" not in {str(r["name"]) for r in _mi}:
                    await db.execute(
                        "ALTER TABLE memory_items ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'observed'")
                    await db.commit()
            self._extra_ready = True

    async def _resolve_source_kind(self, scope_id: str, evidence: Sequence[str],
                                   source_type: str, explicit: Any = "") -> str:
        """按证据消息判定是谁说的：全是 bot 自己发的→assistant_said，否则→user_said。"""
        try:
            from . import provenance as _prov
            flags: list[bool] = []
            if evidence:
                marks = ",".join("?" for _ in evidence)
                rows = await self.storage._fetchall(
                    "SELECT upstream_message_id AS up FROM message_identities"
                    " WHERE scope_id=? AND message_id IN (" + marks + ")",
                    (scope_id, *evidence))
                flags = [str(r["up"] or "").startswith("self:") for r in rows]
            return _prov.classify_source_kind(explicit, source_type, flags)
        except Exception as _err:
            logger.warning("长程记忆：来源细分失败（按 observed）：%s", str(_err)[:100])
            return "observed"

    async def _record_conflicts(self, scope_id: str, kind: str, subject: str,
                                value: str, entry_id: str) -> None:
        try:
            db = self.storage._conn()
            async with self.storage._write_lock:
                await db.execute(conflicts.CONFLICT_DDL)
                await db.execute(conflicts.CONFLICT_INDEX_DDL)
                rows = await self.storage._fetchall(
                    "SELECT entry_id, value FROM catalog_entries"
                    " WHERE scope_id=? AND subject=? AND kind=?",
                    (scope_id, subject, kind))
                old = [r for r in rows if str(r["entry_id"]) != entry_id]
                hits = conflicts.detect_conflict(subject, kind, value, old)
                for hit in hits:
                    await db.execute(
                        "INSERT INTO claim_conflicts(scope_id,subject,predicate_kind,"
                        "old_entry_id,old_value,new_value,verdict,reason_code,created_at)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (scope_id, hit["subject"], hit["predicate_kind"],
                         hit["old_entry_id"], hit["old_value"], hit["new_value"],
                         hit["verdict"], hit["reason_code"], utc_now()))
                    logger.info("长程记忆：矛盾裁决=%s 键=%s|%s",
                                hit["verdict"], str(subject)[:30], kind)
                await db.commit()
        except Exception as error:  # noqa: BLE001
            logger.warning("长程记忆：矛盾裁决失败（不影响落库）：%s", str(error)[:120])

    async def revise(self, scope_id: str, memory_id: str, value: str, evidence_ids: Sequence[str], status: str = "active") -> CatalogEntry:
        if status not in _ALLOWED_STATUS or not value.strip() or not evidence_ids:
            raise ValueError("revision requires valid value, status, and evidence")
        evidence = list(dict.fromkeys(evidence_ids))[:32]
        await self.storage._validate_owned(scope_id, "message_identities", "message_id", evidence)
        current = await self.storage._fetchone("SELECT * FROM memory_items WHERE scope_id=? AND memory_id=?", (scope_id, memory_id))
        if current is None:
            raise KeyError(memory_id)
        db, now = self.storage._conn(), utc_now()
        async with self.storage._write_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await self.storage._fetchone("SELECT COALESCE(MAX(revision_no),0)+1 AS n FROM memory_revisions WHERE memory_id=?", (memory_id,))
                revision_id = uuid.uuid4().hex
                await db.execute("INSERT INTO memory_revisions VALUES(?,?,?,?,?,?)", (revision_id, memory_id, int(row["n"]), value[:8000], "update", now))
                await db.execute("UPDATE memory_items SET status=?,current_revision_id=?,updated_at=? WHERE memory_id=?", (status, revision_id, now, memory_id))
                await db.execute("DELETE FROM memory_evidence WHERE memory_id=?", (memory_id,))
                await db.executemany("INSERT INTO memory_evidence VALUES(?,?)", [(memory_id, item) for item in evidence])
                await db.execute(
                    "UPDATE catalog_entries SET value=?,status=?,evidence_json=?,updated_at=?,"
                    "nature_reason=?,nature_by=?,nature_ver=? WHERE memory_id=?",
                    (value[:8000], status, _json(evidence), now,
                     ("改判依据 %d 条证据（%s）" % (len(evidence), "/".join(evidence[:3])))[:600],
                     "agent", NATURE_VERSION, memory_id))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        result = await self.get(scope_id, memory_id)
        if result is None:
            raise RuntimeError("memory projection missing")
        return result

    async def catalog(self, scope_id: str | Sequence[str], limit: int = 24, kinds: Sequence[str] | None = None, query: str | None = None, min_strength: float = 0.0, auto_inject_only: bool = False, emotion_decay: bool = False) -> list[CatalogEntry]:
        scopes = [scope_id] if isinstance(scope_id, str) else [s for s in scope_id if s]
        if not scopes:
            return []
        clauses, args = [f"scope_id IN ({','.join('?' for _ in scopes)})", "status!='invalid'"], [*scopes]
        if auto_inject_only:
            # 小注入/自动注入只看「该常驻的」：质量门存档的行、被取代的旧行都不占预算
            # （不删、不改；工具/面板/关键词检索仍能拉起来）。
            await self._ensure_extra_columns()
            # 2026-12-04 冷归档：只有 active 才算「该常驻」；archived/cold 即使
            # auto_inject 没清零也不算（自动注入只认热记忆）。
            clauses.append("status='active'")
            clauses.append("COALESCE(auto_inject,1)=1")
            clauses.append("COALESCE(superseded_by,'')=''")
        valid_kinds = [x for x in (kinds or ()) if x in _ALLOWED_KINDS]
        if valid_kinds:
            clauses.append("kind IN (" + ",".join("?" for _ in valid_kinds) + ")")
            args.extend(valid_kinds)
        if query:
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append("(subject LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\')")
            args.extend([pattern, pattern])
        want = _limit(limit, 100)
        # ② 遗忘曲线排序 + 遗忘库过滤：先多取一些，再按「此刻的强度」重排（越久没碰越靠后）。
        #    min_strength>0 时，强度低于它的条目默认不进注入预算（A4 软淘汰），
        #    但**不删数据**：面板、工具、关键词检索仍能把它们拉起来。
        rows = await self.storage._fetchall(
            "SELECT * FROM catalog_entries WHERE " + " AND ".join(clauses)
            + " ORDER BY updated_at DESC LIMIT ?", (*args, min(want * 4, 400)))
        if not rows:
            return []
        from .decay import rank_key as _rank_key

        def _quality_factor(row: Any) -> float:
            # 质量分 30–60 的条目降权（按 quality/100 乘算），下限 0.3，避免一票否决。
            try:
                score = float(row["quality"] or 0)
            except (KeyError, IndexError, TypeError, ValueError):
                return 1.0
            if score <= 0:
                return 1.0     # 老数据没打过分：不降权
            return max(0.3, min(1.0, score / 100.0))

        def _evidence_factor(row: Any) -> float:
            # 证据条数 → 排序乘数（见模块级 evidence_factor / evidence_score）。
            try:
                raw = json.loads(row["evidence_json"] or "[]")
                n = len(raw) if isinstance(raw, list) else 0
            except (KeyError, IndexError, TypeError, ValueError):
                n = 0
            return evidence_factor(n)

        # 2026-12-22 情绪效价衰减正式生效：只在这里（自动注入路径传 emotion_decay=True）
        # 按 mood_events 效价调半衰期系数；任何异常退回 1.0，等同于旧排序。
        _valence_factors: dict[str, float] = {}
        if emotion_decay:
            try:
                from . import emotion_decay as _em
                _ev_map: dict[str, list[str]] = {}
                _mids: list[str] = []
                for _row in rows:
                    try:
                        _ev = json.loads(_row["evidence_json"] or "[]")
                    except Exception:
                        _ev = []
                    _ev = [str(x) for x in _ev if isinstance(x, str)] if isinstance(_ev, list) else []
                    _ev_map[str(_row["entry_id"])] = _ev
                    _mids.extend(_ev)
                if _mids:
                    _vmap = await self.storage.mood_valences_for_messages(_mids)
                    for _row in rows:
                        _vs = [_vmap[m] for m in _ev_map.get(str(_row["entry_id"]), []) if m in _vmap]
                        if _vs:
                            _valence_factors[str(_row["entry_id"])] = _em.half_life_factor(
                                sum(_vs) / len(_vs))
            except Exception:
                _valence_factors = {}

        def _ranked_row(row: Any) -> Any:
            key = _rank_key(
                float(row["importance"] or 0.5), str(row["updated_at"] or ""),
                str(row["last_recall_at"] or ""), int(row["recall_count"] or 0),
                int(row["reinforce_count"] or 0), str(row["kind"] or ""),
                half_life_factor=_valence_factors.get(str(row["entry_id"]), 1.0))
            factor = _quality_factor(row) * _evidence_factor(row)
            if factor < 1.0:
                key = (key[0] * factor, *key[1:])
            return key

        # 影子（2026-12-01）：按状态权重**本来会**跳过/降权谁——只打日志，不改排序。
        try:
            _dropped, _demoted = status_shadow_notes(rows)
            if _dropped or _demoted:
                logger.info("长程记忆：状态权重影子（未生效）本会跳过 %d 条、降权 %d 条：%s",
                            len(_dropped), len(_demoted), "、".join((_dropped + _demoted)[:6]))
        except Exception as _error:  # 影子日志绝不影响注入
            logger.warning("长程记忆：状态权重影子统计失败：%s", str(_error)[:100])
        ranked = sorted(((row, _ranked_row(row)) for row in rows), key=lambda item: item[1], reverse=True)

        # 证据分层影子（2026-12-01）：只算「按认知来源加权后顺序会怎么变」，不改 ranked。
        # 见模块级 evidence_kind_weight / notes/学习-human-like三件套-20261201.md。
        try:
            _head = ranked[:max(8, want * 2)]
            if _head:
                _ids = [str(row["memory_id"]) for row, _key in _head]
                _src_rows = await self.storage._fetchall(
                    "SELECT memory_id, source_type FROM memory_items WHERE memory_id IN ("
                    + ",".join("?" for _ in _ids) + ")", tuple(_ids))
                _src_map = {str(r["memory_id"]): str(r["source_type"] or "") for r in _src_rows}
                _note = evidence_shadow_note([row for row, _key in _head], _src_map, [])
                if _note:
                    _weighted = sorted(
                        ((row, (_key[0] * evidence_kind_weight(_src_map.get(str(row["memory_id"]), "")),) + tuple(_key[1:]))
                         for row, _key in _head),
                        key=lambda item: item[1], reverse=True)
                    _before = [str(row["entry_id"]) for row, _key in _head]
                    _after = [str(row["entry_id"]) for row, _key in _weighted]
                    _moved = sum(1 for a, b in zip(_before, _after) if a != b)
                    logger.info("长程记忆：%s；top%d 顺序变动 %d 处", _note, len(_before), _moved)
        except Exception as _error:  # 影子日志绝不影响注入
            logger.warning("长程记忆：证据分层影子统计失败：%s", str(_error)[:100])
        if min_strength and float(min_strength) > 0:
            def _protected(row):
                try:
                    return str(row["layer"] or "") == "must_remember"
                except Exception:
                    return False
            kept = [item for item in ranked
                    if item[1][0] >= float(min_strength) or _protected(item[0])]
            dropped = len(ranked) - len(kept)
            if dropped:
                logger.info("长程记忆：遗忘库跳过 %d 条（强度<%.2f，仍可检索）",
                            dropped, float(min_strength))
            ranked = kept
        return [_entry(row) for row, _key in ranked[:want]]

    async def catalog_semantic_shadow(self, scope_ids, query: str, *, limit: int = 5,
                                      timeout: float = 2.0) -> list[CatalogEntry] | None:
        """影子（2026-12-20）：用 AMD 训好的记忆 biencoder 检索目录，只打日志不改结果。

        模型/索引在 <plugin_data>/semantic/ 下；DSH_CATALOG_SEMANTIC_MODE=off 可关。
        推理放线程池并限时；缺模型/超时/出错一律静默跳过，绝不影响正常注入。
        """
        try:
            import os
            from pathlib import Path

            mode = str(os.environ.get("DSH_CATALOG_SEMANTIC_MODE", "log") or "log").strip().lower()
            if mode in ("0", "off", "false", "no") or not str(query or "").strip():
                return
            scopes = [str(x) for x in (
                scope_ids if isinstance(scope_ids, (list, tuple, set)) else [scope_ids]) if x]
            if not scopes:
                return
            from . import semantic_catalog as _sem

            base = Path(self.storage.path).parent / "semantic"
            if not _sem.available(base):
                return
            keys = await asyncio.wait_for(
                asyncio.to_thread(_sem.top_keys, base, str(query), 20),
                timeout=max(0.2, float(timeout or 2.0)))
            if not keys:
                return
            ids = [k for k, _s in keys]
            try:
                marks_e = ",".join("?" for _ in ids)
                marks_s = ",".join("?" for _ in scopes)
                rows = await self.storage._fetchall(
                    "SELECT * FROM catalog_entries "
                    "WHERE entry_id IN (" + marks_e + ") AND status='active' "
                    "AND COALESCE(auto_inject,1)=1 AND COALESCE(superseded_by,'')='' "
                    "AND scope_id IN (" + marks_s + ")", (*ids, *scopes))
            except Exception:
                return
            byid = {str(r["entry_id"]): r for r in rows}
            hits10 = [(byid[k], s) for k, s in keys if k in byid][:10]
            hits = hits10[:max(1, int(limit or 5))]
            if not hits:
                return
            shown = "、".join(
                "%s(%.3f)" % (str(r["subject"] or "")[:20], s) for r, s in hits[:3])
            logger.info("长程记忆：catalog_semantic shadow 模式=%s 命中=%d 候选=%s",
                        mode, len(hits), shown)
            # 2026-12-21 精排影子：只对粗排前 10 条重排并打日志，不改注入。
            # 2026-12-22 切正式生效：DSH_CATALOG_RERANK_MODE=on 时按精排顺序取前 limit 条。
            ranked = None
            try:
                rr_mode = str(os.environ.get("DSH_CATALOG_RERANK_MODE", "log") or "log").strip().lower()
                from . import rerank_catalog as _rr
                if rr_mode not in ("0", "off", "false", "no") and _rr.available(base):
                    cand_texts = [("%s\n%s" % (str(r["subject"] or ""), str(r["value"] or "")))[:1000]
                                  for r, _s in hits10]
                    scores = await asyncio.wait_for(
                        asyncio.to_thread(_rr.rank, base, str(query), cand_texts, len(hits10)),
                        timeout=6.0)
                    if scores and len(scores) == len(hits10):
                        order = sorted(range(len(hits10)), key=lambda i: -float(scores[i]))
                        top3 = "、".join(
                            "%s(%.3f)" % (str(hits10[i][0]["subject"] or "")[:20], float(scores[i]))
                            for i in order[:3])
                        logger.info("长程记忆：catalog_rerank shadow 候选=%d top=%s",
                                    len(hits10), top3)
                        ranked = [hits10[i] for i in order]
            except Exception:
                pass
            # 2026-12-22 语义目录正式生效：mode=on 时返回命中条目给上下文并入目录。
            if mode in ("1", "on", "true", "yes"):
                ordered = ranked if ranked is not None else hits10
                picked = ordered[:max(1, int(limit or 5))]
                logger.info("长程记忆：catalog_semantic 生效 取=%d 条（来自 %d 条粗排）",
                            len(picked), len(hits10))
                return [_entry(r) for r, _s in picked]
            return None
        except Exception as _error:
            try:
                logger.info("长程记忆：catalog_semantic shadow 跳过（%s）", str(_error)[:80])
            except Exception:
                pass

    async def get(self, scope_id: str, memory_id: str) -> CatalogEntry | None:
        row = await self.storage._fetchone("SELECT * FROM catalog_entries WHERE scope_id=? AND memory_id=?", (scope_id, memory_id))
        return _entry(row) if row else None


def _entry(row: Any) -> CatalogEntry:
    import json

    def _pick(name: str, default: Any = "") -> Any:
        try:
            value = row[name]
        except (IndexError, KeyError):
            return default
        return default if value is None else value
    return CatalogEntry(
        str(row["entry_id"]), str(row["memory_id"]), str(row["scope_id"]),
        str(row["kind"]), str(row["subject"]), str(row["value"]),
        str(row["status"]), float(row["confidence"]),
        json.loads(row["evidence_json"]), str(row["updated_at"]),
        importance=float(_pick("importance", 0.5) or 0.5),
        strength=float(_pick("strength", -1) or -1),
        recall_count=int(_pick("recall_count", 0) or 0),
        # 2026-12-09 支持分影子：只读这三个原始字段，不改排序/不改库
        reinforce_count=int(_pick("reinforce_count", 0) or 0),
        quality=int(_pick("quality", 0) or 0),
        quality_band=str(_pick("quality_band", "")),
        nature_reason=str(_pick("nature_reason", "")),
        nature_by=str(_pick("nature_by", "")),
        nature_ver=str(_pick("nature_ver", "")),
        last_confirmed_at=str(_pick("last_confirmed_at", "")),
        source_kind=str(_pick("source_kind", "")),
        layer=str(_pick("layer", "")),
        reality=str(_pick("reality", "")))
