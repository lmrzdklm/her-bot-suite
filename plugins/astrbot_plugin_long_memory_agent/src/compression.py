from __future__ import annotations

from astrbot.api import logger

import inspect
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .memory_ledger import MemoryLedger
from .models import StoredMessage, SummaryRecord
from .prompts import (SUMMARY_L1_SYSTEM, SUMMARY_L2_SYSTEM, SUMMARY_L3_SYSTEM,
                      SUMMARY_SYSTEM_PROMPT)
from .p0_body import parse as _p0_parse, render as _p0_render
from .storage import Storage

# 市场规范：日志器必须取自 astrbot.api，插件不自建日志器
LLMCallback = Callable[..., Awaitable[str]]
_REQUIRED_ARRAYS = ("topics", "timeline", "facts", "decisions", "tasks", "open_questions", "conflicts", "citations", "memory_proposals")
# 2026-12-03 压缩回执落盘目录：按模块位置算，别写死 /root
_RECEIPTS_PATH = Path(__file__).resolve().parent.parent / "data" / "compression_receipts.jsonl"


class CompressionService:
    """Creates immutable L1/L2/L3 nodes from validated strict-JSON LLM output."""

    def __init__(self, storage: Storage, llm: LLMCallback, ledger: MemoryLedger | None = None, model: str = "", input_char_budget: int = 50000, p0_enabled: bool = False,
                 growth_gate_enabled: bool = True, growth_min_messages: int = 6, receipts_enabled: bool = True,
                 no_progress_skip_enabled: bool = True) -> None:
        self.storage = storage
        self.llm = llm
        self.ledger = ledger
        self.model = model
        self.input_char_budget = max(1000, int(input_char_budget))
        # 2026-12-01 billion-context P0 第一期：默认关，关着时压缩路径与旧版完全一致。
        self.p0_enabled = bool(p0_enabled)
        # 2026-12-03 billion-context P1：增量门槛（新增消息不够阈值不压）+ 压缩回执。
        # 两个开关默认开；关掉＝旧行为（照旧按 batch_size 能压就压、不落回执）。
        self.growth_gate_enabled = bool(growth_gate_enabled)
        try:
            self.growth_min_messages = max(1, int(growth_min_messages))
        except (TypeError, ValueError):
            self.growth_min_messages = 6
        self.receipts_enabled = bool(receipts_enabled)
        # 2026-12-13 借 dsh-stream-agent 第 2 条：压缩无收益就跳过。
        # 上次压完投影没变小（摘要+换基开销 >= 被丢内容）就记 compaction-no-progress，
        # 下次把积压门槛抬高——反正再压也是白花 token；变小了立即复位。
        self.no_progress_skip_enabled = bool(no_progress_skip_enabled)
        self._no_progress_streak = 0

    async def compress_l1(self, scope_id: str, messages: Sequence[StoredMessage]) -> SummaryRecord:
        if not messages:
            raise ValueError("L1 requires messages")
        self._check_messages(scope_id, messages)
        items = [{"message_id": x.message_id, "seq": x.scope_seq, "sender": x.sender_name, "occurred_at": x.occurred_at, "text": x.text} for x in messages]
        return await self._compress(scope_id, 1, messages[0].scope_seq, messages[-1].scope_seq, items, [x.message_id for x in messages], [])

    async def compress_l2(self, scope_id: str, summaries: Sequence[SummaryRecord]) -> SummaryRecord:
        return await self._compress_summaries(scope_id, 2, summaries, {1})

    async def compress_l3(self, scope_id: str, summaries: Sequence[SummaryRecord]) -> SummaryRecord:
        return await self._compress_summaries(scope_id, 3, summaries, {1, 2})

    async def compress_pending_l1(self, scope_id: str, batch_size: int = 40) -> SummaryRecord | None:
        messages = await self.storage.pending_l1_messages(scope_id, batch_size)
        if not messages:
            return None
        # 2026-12-03 增量门槛（growth gate）：新增消息不足阈值先不压，
        # 避免把正在进行的对话压碎；关掉开关＝旧行为（有几条压几条）。
        # 2026-12-13 借 dsh-stream-agent 第 2 条：上次压缩没收益就临时抬高门槛，
        # 等积压更多再一次性压透（最多抬到 batch_size，永远不会把这条路堵死）。
        effective_min = self.growth_min_messages
        if self.no_progress_skip_enabled and self._no_progress_streak > 0:
            effective_min = min(
                max(1, int(batch_size)),
                max(self.growth_min_messages,
                    self.growth_min_messages + 2 * self._no_progress_streak))
        if self.growth_gate_enabled and len(messages) < effective_min:
            logger.info("长程记忆：增量门槛未到（n=%d < %d，scope=%s%s）",
                        len(messages), effective_min, str(scope_id)[:8],
                        "，无收益跳过加码中" if effective_min > self.growth_min_messages else "")
            return None
        return await self.compress_l1(scope_id, messages)

    async def roll_up(self, scope_id: str, batch: int = 5) -> list[SummaryRecord]:
        """Aggregate unconsumed L1 chunks into L2 and L2s into L3 so memory forms continuously."""
        created: list[SummaryRecord] = []
        batch = max(2, int(batch))
        # 2026-12-13 无收益跳过：上次聚合没变小就多攒几层再压（上限 12，别无限等）。
        if self.no_progress_skip_enabled and self._no_progress_streak > 0:
            batch = min(12, batch + self._no_progress_streak)
        chunks = await self.storage.unconsumed_summaries(scope_id, 1, 2, batch)
        if len(chunks) >= batch:
            created.append(await self.compress_l2(scope_id, chunks))
        episodes = await self.storage.unconsumed_summaries(scope_id, 2, 3, batch)
        if len(episodes) >= batch:
            created.append(await self.compress_l3(scope_id, episodes))
        return created

    async def merge_summaries(self, scope_id: str,
                              summary_ids: "Sequence[str]") -> SummaryRecord:
        """把 bot **自己挑**的若干条同级摘要合并成一条更高层的（L1→L2、L2→L3）。

        这是"压缩"的落地方式（要求优先走它）：内容没丢，只是变精炼；
        层级规则跟自动 roll_up 一致——L1 合成 L2、L2 合成 L3；L3 已经是最顶层，
        合并不了（调用方应该改走遗忘）。
        """
        records = await self.storage.get_summaries_by_ids(scope_id, summary_ids)
        if len(records) < 2:
            raise ValueError("压缩至少要两条摘要（少于两条就没什么可压的）")
        levels = {int(item.level) for item in records}
        if len(levels) != 1:
            raise ValueError("只能合并同一层的摘要（L1 和 L2 不能混在一起压）")
        level = levels.pop()
        if level >= 3:
            raise ValueError("L3 已经是最顶层的长期记忆，没法再往上压——"
                             "真的没用就改用遗忘")
        target = level + 1
        return await self._compress_summaries(
            scope_id, target, records, {level})

    async def _compress_summaries(self, scope_id: str, level: int, summaries: Sequence[SummaryRecord], allowed: set[int]) -> SummaryRecord:
        if not summaries or any(x.scope_id != scope_id or x.level not in allowed for x in summaries):
            raise ValueError(f"L{level} inputs must be same-scope lower-level summaries")
        ordered = sorted(summaries, key=lambda x: x.start_seq)
        items = []
        for x in ordered:
            item = {"summary_id": x.summary_id, "level": x.level,
                    "range": [x.start_seq, x.end_seq], "title": x.title,
                    "body": x.body, "citations": x.citations,
                    "created_at": x.created_at}
            if self.p0_enabled:
                # 第二期起 body 是紧凑文本（老数据仍是 JSON）：两种都要能把
                # header / open_objectives 抽出来喂给上一层，L2/L3 才能“每层重新带一句”。
                parsed = None
                try:
                    value = json.loads(x.body)
                    if isinstance(value, dict):
                        parsed = value
                except (TypeError, ValueError):
                    parsed = None
                if parsed is None:
                    compact = _p0_parse(x.body) or {}
                    item["header"] = str(compact.get("header") or "")[:400]
                    item["open_objectives"] = [
                        {"text": text} for text in (compact.get("open_objectives") or [])]
                else:
                    item["header"] = str(parsed.get("header") or "")[:400]
                    item["open_objectives"] = parsed.get("open_objectives") or []
            items.append(item)
        citations = list(dict.fromkeys(item for summary in ordered for item in summary.citations))
        return await self._compress(scope_id, level, ordered[0].start_seq, ordered[-1].end_seq, items, citations, [x.summary_id for x in ordered])

    async def _compress(self, scope_id: str, level: int, start: int, end: int, items: Sequence[Mapping[str, Any]], citations: Sequence[str], input_summaries: Sequence[str]) -> SummaryRecord:
        packed_items = _pack_items(items, self.input_char_budget)
        # A summary's stored citations are always leaf message_ids (storage
        # enforces it). For L1 those are the item message_ids; for L2/L3 they
        # are the underlying message_ids each input summary already cites.
        allowed_ids = _ids_in_items(packed_items)
        packed_summary_ids = [str(item["summary_id"]) for item in packed_items if "summary_id" in item]
        packed_start, packed_end = _item_range(packed_items, start, end)
        # P0：按层选提示词（关着时全层沿用旧 SUMMARY_SYSTEM_PROMPT）；
        # system 只走 system 位，user 侧不再重复同一段提示词（旧代码两份，等于多付一份 token）。
        system_prompt = self._level_prompt(level)
        prompt = f"level=L{level}\ninput={json.dumps(packed_items, ensure_ascii=False, separators=(',', ':'))}"
        allowed_seqs = _seqs_from_items(packed_items)
        if level == 1:
            # L1 must never poison-pill the scope: a weak model that returns
            # bare-string facts or omits citations used to raise, leaving the
            # batch forever uncovered so no memory ever formed. Parse leniently
            # and fall back to a deterministic summary of the raw messages, so a
            # valid L1 node always lands and the watermark always advances.
            raw = await self._call_llm(system_prompt, prompt, allowed_ids=allowed_ids)
            data = _sanitize_l1(raw, allowed_ids, packed_items,
                                p0=self.p0_enabled, allowed_seqs=allowed_seqs)
        else:
            # Aggregation must not hinge on a weak model quoting the right IDs:
            # the leaf citations are derivable, so sanitize leniently and fall
            # back to the deterministic union (fixes "summary citations must be
            # non-empty input IDs" / "evidence is outside the input manifest").
            raw = await self._call_llm(system_prompt, prompt)
            data = _sanitize_aggregate(raw, allowed_ids, sorted(allowed_ids),
                                       p0=self.p0_enabled, allowed_seqs=allowed_seqs)
        manifest = {"level": level, "messages": sorted(allowed_ids), "summaries": packed_summary_ids, "input_count": len(packed_items)}
        if self.p0_enabled:
            # 摘要头一律代码生成（模型写的 header 在 sanitize 里已丢弃：实测会写出
            # "0K→0K tok"、"b1400-1500" 这类假区间）。
            data["header"] = _p0_header(packed_items, data, packed_start, packed_end)
            # 2026-12-01 第二期：body 直接存紧凑文本（约 300~500 字），不再存 JSON。
            # JSON 里的 facts/decisions/tasks 全部渲染成 bullet，注入/记忆网/面板统一从这里读。
            body = _p0_render(data["header"], data.get("facts"), data.get("decisions"),
                              data.get("tasks"), data.get("open_objectives"))
            if not body:  # 极端：模型什么都没给 → 至少留标题行，别写空 body
                body = data["header"]
        else:
            body_data = {key: data[key] for key in _REQUIRED_ARRAYS
                         if key not in {"topics", "citations", "memory_proposals"}}
            body = json.dumps(body_data, ensure_ascii=False, separators=(",", ":"))
        # 2026-12-16（借 agy-memo-brain）：摘要里漏掉的路径/命令/报错码补回末尾，
        # 只补少量硬线索，不把原文塞回去；失败不影响压缩主流程。
        try:
            from .hard_facts import backfill_hard_facts
            body, _added_facts = backfill_hard_facts(_item_texts(packed_items), body)
            if _added_facts:
                logger.info("长程记忆：摘要补回硬线索 %d 条 %s | L%d",
                            len(_added_facts), "、".join(_added_facts)[:160], int(level))
        except Exception as _err:
            logger.warning("长程记忆：硬线索回填失败（不影响压缩）：%s", str(_err)[:120])
        # 2026-12-13 借 dsh-stream-agent 第 2 条：先算这次压缩到底有没有变小。
        # 仍然照常落摘要（水位必须前进，否则积压永远清不掉），只把「没收益」记进
        # 回执并抬高下一轮门槛，避免反复花 token 压出一样大的东西。
        input_char = 0
        for item in packed_items:
            input_char += len(str(item.get("text") or item.get("body")
                                   or item.get("title") or ""))
        output_char = len(str(body or ""))
        no_progress = bool(self.no_progress_skip_enabled and input_char > 0
                           and output_char >= input_char)
        if no_progress:
            self._no_progress_streak = min(6, self._no_progress_streak + 1)
            logger.info(
                "长程记忆：compaction-no-progress L%d in=%d字 out=%d字"
                "（摘要没变小，下次积压门槛 → %d 条）",
                int(level), input_char, output_char,
                self.growth_min_messages + 2 * self._no_progress_streak)
        elif self.no_progress_skip_enabled:
            self._no_progress_streak = 0
        # 「这段内容发生在什么时候」：L1 看消息时间，L2/L3 看子摘要覆盖的时间范围。
        # 不传的话 store_summary 会记成"写入时间"，导入的老记录就会被当成刚发生的事。
        happened_at = _happened_at(packed_items)
        record = await self.storage.store_summary(scope_id, level, packed_start, packed_end, str(data["title"])[:500], body, data["topics"], data["citations"], packed_summary_ids, manifest, self.model, occurred_at=happened_at)
        # 2026-12-03 压缩回执：这是**所有产出摘要路径**（L1/L2/L3、roll_up、merge_summaries）
        # 的唯一统一返回点，回执与写后回读都挂这里，别在 compress_l1/l2/l3 各抄一份。
        self._record_receipt(scope_id, level, packed_items, body, record.summary_id,
                             input_char=input_char, output_char=output_char,
                             no_progress=no_progress if self.no_progress_skip_enabled else False)
        try:
            from . import write_verify as _write_verify
            _write_verify.note_write(scope_id, "summary", record.summary_id,
                                     str(data.get("title") or ""))
        except Exception:
            pass
        # 影子指标（2026-12-01，借 dsh-lcm）：只记日志，不看结果、不改行为。
        _log_anchor_density(level, packed_items, data)

        if level == 1 and data["topics"]:
            try:
                await self.storage.upsert_topics(scope_id, data["topics"], packed_end)
            except Exception as error:
                logger.warning("group topics upsert failed: %s", str(error)[:160])
        if self.ledger:
            for index, proposal in enumerate(data["memory_proposals"]):
                try:
                    await self.ledger.apply_proposal(
                        scope_id, proposal, f"summary:{record.summary_id}:{index}",
                        occurred_at=happened_at)
                except ValueError:
                    continue
        return record

    def _record_receipt(self, scope_id: str, level: int, packed_items: Sequence[Mapping[str, Any]],
                        body: str, summary_id: str, *, input_char: int | None = None,
                        output_char: int | None = None,
                        no_progress: bool = False) -> None:
        """压缩回执：一行一条 {at, scope_id, level, input_count, input_char,
        output_summary_id, output_char, chars_saved, no_progress}；
        关掉开关＝不落盘。异常只记日志。"""
        if not self.receipts_enabled:
            return
        # 写入守卫 block 模式会返回 VolatileBlocked（summary_id 为空）：没真写就不记回执。
        if not str(summary_id or "").strip():
            return
        try:
            if input_char is None:
                input_char = 0
                for item in packed_items:
                    input_char += len(str(item.get("text") or item.get("body") or item.get("title") or ""))
            if output_char is None:
                output_char = len(str(body or ""))
            input_char = int(input_char)
            output_char = int(output_char)
            chars_saved = max(0, input_char - output_char)
            row = {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "scope_id": str(scope_id),
                "level": int(level),
                "input_count": len(packed_items),
                "input_char": input_char,
                "output_summary_id": str(summary_id),
                "output_char": output_char,
                "chars_saved": chars_saved,
                "no_progress": bool(no_progress),
            }
            _RECEIPTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _RECEIPTS_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            logger.info("长程记忆：压缩回执 L%d scope=%s in=%d条/%d字 out=%d字 saved=%d字%s id=%s",
                        int(level), str(scope_id)[:8], row["input_count"], input_char,
                        output_char, chars_saved,
                        "（无收益）" if no_progress else "", str(summary_id)[:12])
        except Exception as error:
            try:
                logger.info("长程记忆：压缩回执跳过（%s）", str(error)[:120])
            except Exception:
                pass

    def _level_prompt(self, level: int) -> str:
        """按层取提示词：P0 开着用三层专用提示词，关着时旧行为（全层同一段）。"""
        if not self.p0_enabled:
            return SUMMARY_SYSTEM_PROMPT
        return {1: SUMMARY_L1_SYSTEM, 2: SUMMARY_L2_SYSTEM,
                3: SUMMARY_L3_SYSTEM}.get(int(level), SUMMARY_SYSTEM_PROMPT)

    async def _call_llm(self, system_prompt: str, prompt: str, allowed_ids: set[str] | None = None) -> str:
        """Invoke the summary LLM; with allowed_ids, one validation retry on bad IDs."""
        try:
            parameters = inspect.signature(self.llm).parameters
        except (TypeError, ValueError):
            parameters = {}

        async def _invoke(text: str) -> str:
            if len(parameters) >= 2:
                # system 内容只走 system 位（2026-12-01 顺手修掉重复计费）；单参回调
                # （老测试桩 / 无 system 位的适配器）退化成拼在 user 开头。
                return await self.llm(system_prompt, text)
            return await self.llm(f"{system_prompt}\n{text}")

        first = await _invoke(prompt)
        if allowed_ids is None:
            return first
        # 首次输出常把引用 ID 弄错（引用了 manifest 外的 id，或干脆没给 citations）——
        # 把错误反馈给模型重试一次，提升 L1 引用质量；但即便重试仍不理想，下游
        # _sanitize_l1 也会回填，绝不再因此丢批。
        if _l1_citations_valid(first, allowed_ids):
            return first
        retry_prompt = (
            f"{prompt}\n\n注意：你上一次输出的 citations/evidence_ids 引用了输入中"
            "不存在的 ID，或没有给出任何有效引用。只能引用输入数据里出现的 message_id"
            "（看输入项的 message_id 字段），citations 必须非空，"
            "facts/decisions/tasks 每项都要是含 text 与 evidence_ids 的对象，请重新输出严格 JSON。"
        )
        return await _invoke(retry_prompt)

    @staticmethod
    def _check_messages(scope_id: str, messages: Sequence[StoredMessage]) -> None:
        if any(x.scope_id != scope_id for x in messages):
            raise ValueError("cross-scope compression is forbidden")


def _loads_lenient(raw: str) -> Any:
    """模型偶尔在 JSON 外面多说话（```json 代码块、前后寒暄、尾随逗号）。
    先原样解析，不成就剥代码块，再不成抠第一个配对的 {...} 或 [...]
    出来解析——弱模型（如 glm-4-flash）不值得为这点格式差异白烧一次调用。"""
    text = (raw or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    chunk = text[start:i + 1]
                    try:
                        return json.loads(chunk)
                    except json.JSONDecodeError:
                        break
    raise json.JSONDecodeError("no JSON object found", text[:200], 0)


def _validate_response(raw: str, allowed_citations: set[str]) -> dict[str, Any]:
    try:
        data = _loads_lenient(raw)
    except json.JSONDecodeError as error:
        raise ValueError("LLM must return only one strict JSON object") from error
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        raise ValueError("LLM did not return a strict JSON object with title")
    for key in _REQUIRED_ARRAYS:
        if not isinstance(data.get(key), list):
            raise ValueError(f"LLM response field {key} must be an array")
    topics = [str(x)[:200] for x in data["topics"] if isinstance(x, (str, int, float))][:32]
    citations = _evidence_ids(data["citations"], "citations")
    if not citations or not set(citations).issubset(allowed_citations):
        raise ValueError("summary citations must be non-empty input IDs")
    for key in ("facts", "decisions", "tasks"):
        for item in data[key]:
            if not isinstance(item, dict):
                raise ValueError(f"{key} entries must be objects with evidence_ids")
            evidence = _evidence_ids(item.get("evidence_ids"), f"{key}.evidence_ids")
            if not set(evidence).issubset(allowed_citations):
                raise ValueError(f"{key} evidence is outside the input manifest")
    proposals: list[dict[str, Any]] = []
    for value in data["memory_proposals"]:
        if not isinstance(value, dict):
            raise ValueError("memory proposals must be objects")
        evidence = _evidence_ids(value.get("evidence_ids"), "memory_proposals.evidence_ids")
        if not set(evidence).issubset(allowed_citations):
            raise ValueError("memory proposal evidence is outside the input manifest")
        proposal = dict(value)
        proposal["evidence_ids"] = evidence
        proposals.append(proposal)
    data["topics"], data["citations"], data["memory_proposals"] = topics, citations, proposals
    return data


def _evidence_ids(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be an array")
    ids = list(dict.fromkeys(str(item) for item in value if str(item)))
    if not ids:
        raise ValueError(f"{field} must not be empty")
    return ids


def _clean_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(item) for item in value if str(item)))


# ---------------------------------------------------------------- P0 字段助手（2026-12-01）
_P0_TEXT_CAP = 200          # 单项 text 上限（防模型不守字数导致成本反弹）
_P0_REFS_CAP = 6            # 单项 refs 上限
_P0_HEADER_CAP = 400
_P0_COUNTS = {"facts": 8, "decisions": 5, "tasks": 5, "open_objectives": 5}


def _seqs_from_items(items: Sequence[Mapping[str, Any]]) -> set[int]:
    """refs 的允许集合：L1 用输入消息的真实 scope_seq；L2/L3 输入块只有 range，
    用该 range 覆盖到的全部 seq（近似“真实 seq”）。"""
    seqs: set[int] = set()
    for item in items or ():
        if not isinstance(item, Mapping):
            continue
        seq = item.get("seq")
        if seq is not None:
            try:
                seqs.add(int(seq))
            except (TypeError, ValueError):
                pass
            continue
        rng = item.get("range")
        if isinstance(rng, (list, tuple)) and len(rng) >= 2:
            try:
                low, high = int(rng[0]), int(rng[-1])
            except (TypeError, ValueError):
                continue
            if 0 <= high - low <= 5000:
                seqs.update(range(low, high + 1))
    return seqs


def _p0_refs(value: Any, allowed_seqs: set[int] | None) -> list[int]:
    """只收真实 seq、去重、封顶；坏值丢掉（不因此丢整条事实）。"""
    refs: list[int] = []
    for raw in value if isinstance(value, (list, tuple)) else ():
        try:
            num = int(raw)
        except (TypeError, ValueError):
            continue
        if allowed_seqs is not None and num not in allowed_seqs:
            continue
        if num not in refs:
            refs.append(num)
        if len(refs) >= _P0_REFS_CAP:
            break
    return refs


def _p0_header(items: Sequence[Mapping[str, Any]], data: Mapping[str, Any],
               start: int, end: int) -> str:
    """摘要头由代码算（模型算不准：实测写出 0K→0K tok / 假区间）。"""
    in_chars = sum(len(str(item.get("text") or item.get("body") or ""))
                   for item in items if isinstance(item, Mapping))
    out_chars = sum(len(str(entry.get("text") or ""))
                    for key in ("timeline", "facts", "decisions", "tasks", "open_objectives")
                    for entry in (data.get(key) or ()) if isinstance(entry, Mapping))
    topics = "、".join(str(x) for x in (data.get("topics") or [])[:5])
    header = (f"Source: b{int(start)}-b{int(end)} "
              f"({in_chars / 1500:.1f}K→{out_chars / 1500:.1f}K tok, {len(items)}条). "
              f"[{topics}]")
    return header[:_P0_HEADER_CAP]


def _p0_fix_entries(entries: Any, allowed: set[str], citations: Sequence[str],
                    *, allowed_seqs: set[int] | None, with_because: bool,
                    with_evidence: bool = True) -> list[dict[str, Any]]:
    """P0 facts/decisions/tasks/open_objectives 的宽容清洗：text/refs/evidence_ids
    逐项校验，超长截断、坏 refs 丢引用不丢条目。"""
    cleaned: list[dict[str, Any]] = []
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, str):
            entry = {"text": entry}
        if not isinstance(entry, dict):
            continue
        text = _entry_text(entry)
        if not text:
            continue
        fixed: dict[str, Any] = {"text": text[:_P0_TEXT_CAP],
                                 "refs": _p0_refs(entry.get("refs"), allowed_seqs)}
        if with_evidence:
            fixed["evidence_ids"] = ([e for e in _clean_ids(entry.get("evidence_ids")) if e in allowed]
                                     or citations[:1])
        if with_because:
            fixed["because"] = str(entry.get("because") or "").strip()[:_P0_TEXT_CAP]
        cleaned.append(fixed)
    return cleaned


def _p0_cap(entries: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return entries[:int(_P0_COUNTS.get(key, 8))]


def _sanitize_aggregate(raw: str, allowed: set[str], inherited: Sequence[str],
                        *, p0: bool = False,
                        allowed_seqs: set[int] | None = None) -> dict[str, Any]:
    """Lenient L2/L3 validation. The prose comes from the model; the leaf
    citations are authoritative and derivable, so we never reject an aggregate
    just because a weak model quoted summary_ids instead of message_ids —
    invalid references are filtered and back-filled from ``inherited``."""
    try:
        data = _loads_lenient(raw) if p0 else json.loads(raw.strip())
    except Exception as error:
        raise ValueError("LLM must return only one strict JSON object") from error
    if not isinstance(data, dict):
        raise ValueError("LLM did not return a strict JSON object with title")
    # 2026-12-01 22:30 修：P0 的 L2/L3 提示词只写「字段同 L1」，弱模型实测把 title
    # 省掉（13/13 次聚合全挂 → 21:41 起 L2/L3 一条没生成）。title 是唯一硬要求却
    # 不该决定整条聚合的生死：缺了就从正文里合成一个，跟 _sanitize_l1 的兜底一致。
    _title = data.get("title")
    if not isinstance(_title, str) or not _title.strip():
        data["title"] = _fallback_aggregate_title(data)
    else:
        data["title"] = _title.strip()
    for key in _REQUIRED_ARRAYS:
        if not isinstance(data.get(key), list):
            data[key] = []
    if p0:
        data["header"] = ""     # 模型给的丢弃，由代码填
        data["open_objectives"] = (data.get("open_objectives")
                                   if isinstance(data.get("open_objectives"), list) else [])
    topics = [str(x)[:200] for x in data["topics"] if isinstance(x, (str, int, float))][:32]
    fallback = [str(x) for x in inherited if str(x) in allowed]
    citations = [c for c in _clean_ids(data["citations"]) if c in allowed] or fallback
    citations = list(dict.fromkeys(citations))
    if not citations:
        raise ValueError("summary citations must be non-empty input IDs")

    if p0:
        data["facts"] = _p0_cap(_p0_fix_entries(data["facts"], allowed, citations,
                                                allowed_seqs=allowed_seqs, with_because=False), "facts")
        data["decisions"] = _p0_cap(_p0_fix_entries(data["decisions"], allowed, citations,
                                                    allowed_seqs=allowed_seqs, with_because=True), "decisions")
        data["tasks"] = _p0_cap(_p0_fix_entries(data["tasks"], allowed, citations,
                                                allowed_seqs=allowed_seqs, with_because=False), "tasks")
        data["open_objectives"] = _p0_cap(_p0_fix_entries(data["open_objectives"], allowed, citations,
                                                          allowed_seqs=allowed_seqs, with_because=False,
                                                          with_evidence=False),
                                          "open_objectives")
        data["timeline"] = [str(x)[:200] for x in data["timeline"]][:8]
        data["open_questions"] = [str(x)[:200] for x in data["open_questions"]][:3]
        data["conflicts"] = [str(x)[:200] for x in data["conflicts"]][:3]
        data["topics"] = topics
        data["citations"] = citations
        proposals_p0: list[dict[str, Any]] = []
        for value in data["memory_proposals"][:3]:
            if not isinstance(value, dict):
                continue
            proposal = dict(value)
            proposal["evidence_ids"] = ([e for e in _clean_ids(value.get("evidence_ids")) if e in allowed]
                                        or citations[:1])
            proposals_p0.append(proposal)
        data["memory_proposals"] = proposals_p0
        return data

    def _fix(items: Any) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            evidence = [e for e in _clean_ids(item.get("evidence_ids")) if e in allowed] or citations[:1]
            fixed = dict(item)
            fixed["evidence_ids"] = evidence
            cleaned.append(fixed)
        return cleaned

    data["facts"], data["decisions"], data["tasks"] = _fix(data["facts"]), _fix(data["decisions"]), _fix(data["tasks"])
    data["topics"], data["citations"], data["memory_proposals"] = topics, citations, _fix(data["memory_proposals"])
    return data


def _l1_citations_valid(raw: str, allowed: set[str]) -> bool:
    """Cheap gate for the one L1 retry: did the model cite at least one real
    message_id? Non-JSON or all-foreign citations trigger a single reprompt."""
    try:
        data = json.loads(raw.strip())
    except Exception:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("citations"), list):
        return False
    return any(str(item) in allowed for item in data["citations"])


def _entry_text(item: Any) -> str:
    """Pull a human-readable line out of a fact/decision/task entry that may be
    an object (various key names) or a bare string a weak model emitted."""
    if isinstance(item, dict):
        for key in ("text", "fact", "decision", "task", "value", "summary", "detail"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    if isinstance(item, (str, int, float)):
        return str(item).strip()
    return ""


def _fallback_title(items: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic L1 title when the model gives none: never leave it blank."""
    senders: list[str] = []
    for item in items:
        name = str(item.get("sender") or "").strip()
        if name and name not in senders:
            senders.append(name)
        if len(senders) >= 3:
            break
    first_text = ""
    for item in items:
        text = str(item.get("text") or "").strip()
        if text:
            first_text = text[:40]
            break
    who = "、".join(senders) if senders else "群友"
    head = f"{who}的{len(items)}条消息"
    return (f"{head}：{first_text}" if first_text else head)[:200]


def _fallback_aggregate_title(data: Mapping[str, Any]) -> str:
    """L2/L3 没给 title 时从正文合成（不让格式小毛病废掉整条聚合）。"""
    for key in ("facts", "decisions", "tasks", "open_objectives"):
        for entry in data.get(key) or ():
            if isinstance(entry, Mapping):
                text = str(entry.get("text") or "").strip()
                if text:
                    return text[:60]
    topics = [str(x) for x in (data.get("topics") or []) if str(x).strip()]
    if topics:
        return "、".join(topics[:3])[:60]
    header = str(data.get("header") or "").strip()
    if header:
        return header[:60]
    return "聚合摘要"


def _sanitize_l1(raw: str, allowed: set[str], items: Sequence[Mapping[str, Any]],
                 *, p0: bool = False,
                 allowed_seqs: set[int] | None = None) -> dict[str, Any]:
    """Lenient L1 validation with a deterministic fallback. The prose is the
    model's; the citations are authoritative message_ids we own. We never raise:
    a broken or empty LLM response still yields a valid, storable L1 node (with
    a synthesized title and full-batch citations), so memory keeps forming and
    the scope's compression watermark always advances.

    P0（2026-12-01）：额外清洗 facts/decisions/tasks 的 refs（真实 seq，坏值丢引用
    不丢条目）、decisions.because、open_objectives；header 一律丢弃由代码生成。"""
    try:
        data = _loads_lenient(raw) if p0 else json.loads(raw.strip())
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in _REQUIRED_ARRAYS:
        if not isinstance(data.get(key), list):
            data[key] = []
    if p0:
        data["header"] = ""     # 模型给的丢弃，由代码填
        data["open_objectives"] = (data.get("open_objectives")
                                   if isinstance(data.get("open_objectives"), list) else [])
    topics = [str(x)[:200] for x in data["topics"] if isinstance(x, (str, int, float))][:32]
    batch_ids = [str(item.get("message_id")) for item in items if item.get("message_id")]
    # L1 summarizes every message in the batch, so citing all of them is always
    # correct — that is the back-fill when the model cites nothing valid.
    citations = [c for c in _clean_ids(data["citations"]) if c in allowed]
    citations = list(dict.fromkeys(citations)) or batch_ids
    if not citations:
        raise ValueError("L1 batch carried no message ids")

    if p0:
        data["facts"] = _p0_cap(_p0_fix_entries(data["facts"], allowed, citations,
                                                allowed_seqs=allowed_seqs, with_because=False), "facts")
        data["decisions"] = _p0_cap(_p0_fix_entries(data["decisions"], allowed, citations,
                                                    allowed_seqs=allowed_seqs, with_because=True), "decisions")
        data["tasks"] = _p0_cap(_p0_fix_entries(data["tasks"], allowed, citations,
                                                allowed_seqs=allowed_seqs, with_because=False), "tasks")
        data["open_objectives"] = _p0_cap(_p0_fix_entries(data["open_objectives"], allowed, citations,
                                                          allowed_seqs=allowed_seqs, with_because=False,
                                                          with_evidence=False),
                                          "open_objectives")
        data["timeline"] = [str(x)[:200] for x in data["timeline"]][:8]
        data["open_questions"] = [str(x)[:200] for x in data["open_questions"]][:3]
        data["conflicts"] = [str(x)[:200] for x in data["conflicts"]][:3]
        title = str(data.get("title") or "").strip() or _fallback_title(items)
        data["title"] = title[:500]
        data["topics"], data["citations"] = topics, citations
        proposals: list[dict[str, Any]] = []
        for value in data["memory_proposals"][:3]:
            if isinstance(value, dict):
                proposal = dict(value)
                proposal["evidence_ids"] = ([e for e in _clean_ids(value.get("evidence_ids")) if e in allowed]
                                            or citations[:1])
                proposals.append(proposal)
        data["memory_proposals"] = proposals
        return data

    def _fix(entries: Any) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for item in entries if isinstance(entries, list) else []:
            text = _entry_text(item)
            if not text:
                continue
            evidence = [
                e for e in _clean_ids(item.get("evidence_ids") if isinstance(item, dict) else None)
                if e in allowed
            ] or citations[:1]
            fixed = dict(item) if isinstance(item, dict) else {}
            fixed["text"] = text[:600]
            fixed["evidence_ids"] = evidence
            cleaned.append(fixed)
        return cleaned

    title = str(data.get("title") or "").strip() or _fallback_title(items)
    data["facts"], data["decisions"], data["tasks"] = _fix(data["facts"]), _fix(data["decisions"]), _fix(data["tasks"])
    proposals: list[dict[str, Any]] = []
    for value in data["memory_proposals"]:
        if not isinstance(value, dict):
            continue
        evidence = [e for e in _clean_ids(value.get("evidence_ids")) if e in allowed] or citations[:1]
        proposal = dict(value)
        proposal["evidence_ids"] = evidence
        proposals.append(proposal)
    data["title"] = title[:500]
    data["topics"], data["citations"], data["memory_proposals"] = topics, citations, proposals
    return data


def _pack_items(items: Sequence[Mapping[str, Any]], budget: int) -> list[dict[str, Any]]:
    packed: list[dict[str, Any]] = []
    for item in items:
        candidate = [*packed, dict(item)]
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) > budget:
            break
        packed = candidate
    if not packed:
        raise ValueError("first compression item exceeds input budget")
    return packed


def _ids_in_items(items: Sequence[Mapping[str, Any]]) -> set[str]:
    """Message IDs the aggregate may cite: L1 items carry them as `message_id`,
    L2/L3 items carry the underlying ones inside each summary's `citations`."""
    result: set[str] = set()
    for item in items:
        if item.get("message_id"):
            result.add(str(item["message_id"]))
        result.update(str(value) for value in item.get("citations", []) if str(value))
    return result


def _happened_at(items: Sequence[Mapping[str, Any]]) -> str:
    """这段内容**什么时候发生的**：取输入项里最早的时间（L1 是消息、L2/L3 是子摘要）。

    取"最早"而不是"最晚"：一条记忆说的是"从那时开始发生的事"，配上时间纪律里
    "先跟 now 比"，最早的锚点最不容易把旧事说成新事。
    """
    stamps: list[str] = []
    for item in items:
        for key in ("occurred_at", "at", "created_at"):
            value = str(item.get(key) or "").strip()
            if value:
                stamps.append(value)
                break
    if not stamps:
        return ""
    try:
        return min(stamps)
    except Exception:
        return stamps[0]


def _item_range(items: Sequence[Mapping[str, Any]], fallback_start: int, fallback_end: int) -> tuple[int, int]:
    first, last = items[0], items[-1]
    start = int(first.get("seq", first.get("range", [fallback_start])[0]))
    last_range = last.get("range", [fallback_end, fallback_end])
    end = int(last.get("seq", last_range[-1]))
    return start, end



# ---------------------------------------------------------------- 摘要锚点密度（影子）
# 2026-12-01 借 dsh-lcm 的度量口径（bench/REPORT.md：散文请求保留 ~40% 原样字面量，
# 逐条枚举 ~74%）。这里只**统计并打日志**，不改变提示词以外的任何行为（提示词另见 prompts.py）。
_DATE_ANCHOR = re.compile(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?")
_CN_DATE_ANCHOR = re.compile(r"\d{1,2}月\d{1,2}[日号]")
_NUM_ANCHOR = re.compile(r"\d+(?:\.\d+)?(?:%|元|块|万|天|小时|分钟|次|条|人|岁|日|年|MB|GB|KB|ms)")
_ASCII_ANCHOR = re.compile(r"[A-Za-z][A-Za-z0-9_./-]{2,}")
_QUOTED_ANCHOR = re.compile(r"[「“\"]([^」”\"]{2,24})[」”\"]")


_JSON_KEYS = {"timeline", "facts", "decisions", "tasks", "open_questions", "conflicts",
              "faceIndex", "faceText", "faceId", "sub_type", "file_size", "file_name",
              "file_url", "file", "url", "md5", "sha1", "sha256", "size", "id", "app",
              "topics", "title", "text", "body", "citations", "memory_proposals",
              "evidence_ids", "summary_id", "message_id", "kind", "subject", "value",
              "confidence", "source_type", "level", "range", "origin", "created_at"}
_ANCHOR_NOISE = {k.lower() for k in _JSON_KEYS} | {
    "faceindex", "facetext", "facetype", "packid", "mime", "mime_type", "width", "height",
}
_HEX_ID = re.compile(r"^[0-9a-f]{24,}$", re.IGNORECASE)
_JSON_PUNCT = re.compile(r'[\[\]{}",:]')


def _flatten_json_text(value: Any, depth: int = 0) -> list[str]:
    """把 JSON 结构里的**字符串值**拍平成文本（键名不算内容，避免把字段名当锚点）。"""
    if depth > 6:
        return []
    out: list[str] = []
    if isinstance(value, str):
        text = value.strip()
        if text and not _HEX_ID.match(text):
            out.append(text)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) in _JSON_KEYS:
                if str(key) in {"evidence_ids", "citations", "memory_proposals", "summary_id", "message_id"}:
                    continue  # 结构性 ID 不进锚点（由 citations 字段单独承载）
            out.extend(_flatten_json_text(item, depth + 1))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_flatten_json_text(item, depth + 1))
    return out


def _item_texts(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """把一批压缩输入拍平成文本：L1 是消息 text，L2/L3 是子摘要 body 里的正文。"""
    texts: list[str] = []
    for item in items or ():
        if not isinstance(item, Mapping):
            continue
        for key in ("text", "body", "title"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            if key == "body" or value.lstrip()[:1] in "{[":
                # L2/L3 的 body、以及被存成 JSON 的消息（QQ 表情/媒体段）：
                # 只取里面的正文，别把字段名当锚点。
                try:
                    loaded = json.loads(value)
                except (TypeError, ValueError):
                    texts.append(value)
                    continue
                flattened = _flatten_json_text(loaded)
                texts.extend(flattened if flattened else [])
            else:
                texts.append(value)
    return texts


def anchor_candidates(texts: Sequence[str], limit: int = 40) -> list[str]:
    """从输入里挑可核对的锚点：日期、带单位的数字、文件名/ID/URL、引号里的原话。

    纯 ASCII 英文词(who/the/what)不算锚点：除非带数字或 _ . / - 分隔符，
    否则会把普通英文句子当成锚点，把密度算虚。
    """
    if limit <= 0:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def push(value: str) -> None:
        token = str(value or "").strip()[:80]
        if not token:
            return
        if _HEX_ID.match(token) or _JSON_PUNCT.search(token):
            return  # 内部消息ID / JSON 残片不是"能被复述回来核对"的锚点
        if token.lower() in _ANCHOR_NOISE or token.startswith("//"):
            return  # QQ 表情/媒体段的结构字段与协议相对 URL 地址
        key = token.lower()
        if key in seen:
            return
        seen.add(key)
        found.append(token)

    for raw in texts or ():
        text = str(raw or "")
        if not text:
            continue
        for pattern in (_DATE_ANCHOR, _CN_DATE_ANCHOR, _NUM_ANCHOR):
            for match in pattern.finditer(text):
                push(match.group(0))
        for match in _ASCII_ANCHOR.finditer(text):
            token = match.group(0)
            if re.search(r"[\d_./-]", token):
                # 绝对路径的 / 和 ~ 前缀不在 ASCII 模式里，往前补回来（/root/a/main.py）
                start = match.start()
                while start > 0 and text[start - 1] in "/~":
                    start -= 1
                push(text[start:match.end()])
        for match in _QUOTED_ANCHOR.finditer(text):
            push(match.group(1))
    return found[:limit]


def anchor_density(input_texts: Sequence[str], output_text: str,
                   limit: int = 40) -> tuple[int, int, float]:
    """返回 (被摘要保留的锚点数, 锚点总数, 覆盖率 0~1)。ASCII 比较忽略大小写。"""
    anchors = anchor_candidates(input_texts, limit)
    total = len(anchors)
    if total == 0:
        return 0, 0, 1.0
    haystack = str(output_text or "").lower()
    covered = sum(1 for anchor in anchors if anchor.lower() in haystack)
    return covered, total, covered / total


def _log_anchor_density(level: int, items: Sequence[Mapping[str, Any]],
                        data: Mapping[str, Any]) -> None:
    """只打日志：这一段摘要把输入里多少锚点原样带了出来（less = 以后核对更难）。"""
    try:
        texts = _item_texts(items)
        pieces = [str(data.get("title") or "")]
        for key in ("timeline", "facts", "decisions", "tasks", "open_objectives", "open_questions"):
            for entry in (data.get(key) or ()):
                if isinstance(entry, Mapping):
                    pieces.append(str(entry.get("text") or ""))
                else:
                    pieces.append(str(entry))
        output = "\n".join(pieces)
        covered, total, ratio = anchor_density(texts, output)
        if total < 5:
            return
        logger.info("长程记忆：摘要锚点密度 %d/%d（%.0f%%）| level=L%d | 输出 %d 字",
                    covered, total, ratio * 100, level, len(output))
        if covered < total:
            haystack = output.lower()
            missed = [a for a in anchor_candidates(texts) if a.lower() not in haystack][:6]
            if missed:
                logger.info("长程记忆：摘要漏掉的锚点 %s", "、".join(missed))
    except Exception as error:  # 影子指标绝不能影响压缩主流程
        logger.warning("长程记忆：锚点密度统计失败（不影响主流程）：%s", str(error)[:120])
