# -*- coding: utf-8 -*-
"""日记长期记忆（原 astrbot_plugin_diary，已并入长程记忆）。

数据仍放 data/plugin_data/astrbot_plugin_diary/diary.db，配置沿用
data/config/astrbot_plugin_diary_config.json（enable / 结算时间 / 主动消息等），
所以合并前后日记内容与开关行为一致。壳层（工具/命令/钩子）在 main.py。
"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.provider import LLMResponse, ProviderRequest

from . import history, recall, settlement, view
from .store import Entry, days_ago, iso, parse
from .tiers import TIERS, expires_at, tier_of

try:
    from astrbot.core.agent.message import TextPart
except Exception:  # pragma: no cover
    TextPart = None  # type: ignore[assignment]

try:
    import astrbot.api.message_components as Comp
    from astrbot.core.message.message_event_result import MessageChain
except Exception:  # pragma: no cover
    Comp = None  # type: ignore[assignment]
    MessageChain = None  # type: ignore[assignment]

DEFAULT_CONFIG: dict[str, Any] = {
    "enable": True,
    "max_fuzzy_entries": 6,
    "recent_slots": 2,
    "default_share": "guarded",
    "history_cache_size": 300,
    "history_query_limit": 16,
    "capture_all_messages": True,
    "inject_diary": True,
    "inject_settlement": True,
    "settlement_time": "00:05",
    "settlement_target_umo": "",
    "proactive_enable": False,
    "proactive_umo": "",
    "proactive_windows": "09:30-11:30,20:30-22:30",
    "proactive_daily_cap": 2,
    "proactive_min_gap_hours": 3,
    "proactive_chance": 0.25,
    "proactive_check_minutes": 10,
    "proactive_max_chars": 120,
}


class DiaryService:
    """日记插件主类。"""

    def __init__(self, context, data_dir, config: dict | None = None):
        self.context = context
        self.cfg: dict[str, Any] = {**DEFAULT_CONFIG, **(config or {})}
        self.data_dir = Path(data_dir)
        from .store import DiaryStore

        self.store = DiaryStore(self.data_dir / "diary.db")
        self._closing = False
        self._settlement_task: asyncio.Task | None = None
        self._proactive_task: asyncio.Task | None = None
        self._capture_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        """启动凌晨结算与主动消息循环。"""
        self._closing = False
        self._settlement_task = asyncio.create_task(self._settlement_loop())
        self._proactive_task = asyncio.create_task(self._proactive_loop())
        logger.info("[diary] 日记插件已启动，数据目录：%s", self.data_dir)

    async def stop(self) -> None:
        """停止后台任务并关闭数据库。"""
        self._closing = True
        if self._settlement_task is not None:
            self._settlement_task.cancel()
            try:
                await self._settlement_task
            except (asyncio.CancelledError, Exception):
                pass
            self._settlement_task = None
        if self._proactive_task is not None:
            self._proactive_task.cancel()
            try:
                await self._proactive_task
            except (asyncio.CancelledError, Exception):
                pass
            self._proactive_task = None
        for task in list(self._capture_tasks):
            task.cancel()
        self._capture_tasks.clear()
        try:
            self.store.close()
        except Exception:
            logger.debug("[diary] 关闭数据库时出错", exc_info=True)

    # ------------------------------------------------------------ 工具方法

    def _now(self) -> datetime:
        """本地当前时间（带时区）。"""
        return datetime.now().astimezone()

    def _today(self) -> str:
        """今天的日期串，用于「同一天只延长一次」。"""
        return self._now().strftime("%Y-%m-%d")

    def _session_name(self, event: AstrMessageEvent) -> str:
        """把会话写成「群 1128890873 / 私聊 阿伟」。"""
        try:
            group_id = str(event.get_group_id() or "").strip()
        except Exception:
            group_id = ""
        if group_id:
            return f"群 {group_id}"
        try:
            sender = str(event.get_sender_name() or event.get_sender_id() or "").strip()
        except Exception:
            sender = ""
        return f"私聊 {sender}" if sender else "私聊"

    def _same_session(self, event: AstrMessageEvent, entry: Entry) -> bool:
        """这条日记是不是在当前会话里写下的。"""
        try:
            return str(entry.origin_umo or "") == str(event.unified_msg_origin)
        except Exception:
            return False

    def _entry_or_none(self, entry_id: str) -> Entry | None:
        """按 id 取日记。"""
        return self.store.get(str(entry_id or "").strip())

    def _share_default(self) -> str:
        """配置里的默认跨会话可见度。"""
        value = str(self.cfg.get("default_share", "guarded")).strip()
        return value if value in {"open", "guarded", "secret"} else "guarded"

    # ------------------------------------------------------------ 消息缓存

    def schedule_capture(self, event: AstrMessageEvent) -> None:
        """把一条消息排进短期缓存。"""
        if not self.cfg.get("enable", True) or not self.cfg.get(
            "capture_all_messages", True
        ):
            return
        try:
            if str(event.get_sender_id()) == str(event.get_self_id()):
                return
            text = (event.message_str or "").strip()
            if not text:
                return
            payload = {
                "umo": event.unified_msg_origin,
                "session_name": self._session_name(event),
                "role": "user",
                "sender_name": str(event.get_sender_name() or ""),
                "sender_id": str(event.get_sender_id() or ""),
                "content": text,
                "now": self._now(),
            }
        except Exception:
            logger.debug("[diary] 读取消息失败，跳过缓存", exc_info=True)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._write_message(payload))
        self._capture_tasks.add(task)
        task.add_done_callback(self._capture_tasks.discard)

    async def _write_message(self, payload: dict[str, Any]) -> None:
        """异步写一条消息并裁剪缓存。"""
        try:
            await asyncio.to_thread(
                self.store.add_message,
                umo=payload["umo"],
                session_name=payload["session_name"],
                role=payload["role"],
                sender_name=payload["sender_name"],
                sender_id=payload["sender_id"],
                content=payload["content"],
                now=payload["now"],
            )
            await asyncio.to_thread(
                self.store.trim_messages, int(self.cfg.get("history_cache_size", 300))
            )
        except Exception:
            logger.debug("[diary] 写消息缓存失败", exc_info=True)


    # ------------------------------------------------------------ 注入

    async def inject_diary(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """在请求前注入凌晨结算与日记的模糊视图。"""
        if not self.cfg.get("enable", True):
            return
        try:
            text = await self._build_injection(event)
        except Exception:
            logger.error("[diary] 构建注入内容失败", exc_info=True)
            return
        if not text:
            return
        if TextPart is None:  # pragma: no cover - 旧版本回退
            req.system_prompt = f"{req.system_prompt}\n\n{text}"
            return
        if getattr(req, "extra_user_content_parts", None) is None:
            req.extra_user_content_parts = []
        req.extra_user_content_parts.append(TextPart(text=text).mark_as_temp())

    async def _build_injection(self, event: AstrMessageEvent) -> str:
        """拼出这一轮要注入的文本。"""
        now = self._now()
        chunks: list[str] = []

        if self.cfg.get("inject_settlement", True):
            pending = await asyncio.to_thread(
                self.store.meta_get, "pending_settlement"
            )
            if pending:
                chunks.append(pending)
                await asyncio.to_thread(self.store.meta_set, "pending_settlement", "")

        if self.cfg.get("inject_diary", True):
            entries = await asyncio.to_thread(self.store.list_entries)
            picked = recall.select(
                entries,
                getattr(event, "message_str", "") or "",
                now,
                limit=int(self.cfg.get("max_fuzzy_entries", 6)),
                recent_slots=int(self.cfg.get("recent_slots", 2)),
            )
            if picked:
                chunks.append(view.render_block(picked, now, len(picked)))
        return "\n\n".join(chunks)

    async def capture_reply(self, event: AstrMessageEvent, resp: LLMResponse) -> None:
        """把她的回复也记进短期缓存。"""
        if not self.cfg.get("enable", True) or not self.cfg.get(
            "capture_all_messages", True
        ):
            return
        try:
            chain = getattr(resp, "result_chain", None)
            text = chain.get_plain_text() if chain is not None else ""
            text = (text or "").strip()
            if not text:
                return
            payload = {
                "umo": event.unified_msg_origin,
                "session_name": self._session_name(event),
                "role": "assistant",
                "sender_name": "她",
                "sender_id": "",
                "content": text,
                "now": self._now(),
            }
        except Exception:
            logger.debug("[diary] 读取回复失败，跳过缓存", exc_info=True)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._write_message(payload))
        self._capture_tasks.add(task)
        task.add_done_callback(self._capture_tasks.discard)

    # ------------------------------------------------------------ 凌晨结算

    def _settle_hm(self) -> tuple[int, int]:
        """解析配置里的结算时刻。"""
        raw = str(self.cfg.get("settlement_time", "00:05")).strip()
        try:
            hour_text, minute_text = raw.split(":", 1)
            hour = max(0, min(23, int(hour_text)))
            minute = max(0, min(59, int(minute_text)))
        except Exception:
            hour, minute = 0, 5
        return hour, minute

    def _next_settlement(self, now: datetime) -> datetime:
        """下一次结算时间。"""
        hour, minute = self._settle_hm()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target

    async def _settlement_loop(self) -> None:
        """每天到点结算；启动时补一次错过的。"""
        try:
            await self._catch_up_settlement()
            while not self._closing:
                now = self._now()
                target = self._next_settlement(now)
                await asyncio.sleep(max(1.0, (target - now).total_seconds()))
                if self._closing:
                    return
                await self._run_settlement()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("[diary] 结算循环异常退出", exc_info=True)

    async def _catch_up_settlement(self) -> None:
        """如果昨天到点之后没结算过，启动时补一次。"""
        now = self._now()
        last = await asyncio.to_thread(self.store.meta_get, "last_settlement_date")
        if last == now.strftime("%Y-%m-%d"):
            return
        hour, minute = self._settle_hm()
        if (now.hour, now.minute) >= (hour, minute):
            await self._run_settlement()

    async def _run_settlement(self) -> None:
        """生成结算清单并记下提醒时间。"""
        now = self._now()
        entries = await asyncio.to_thread(self.store.list_entries)
        result = settlement.build(entries, now)
        if not result.empty:
            pending = await asyncio.to_thread(
                self.store.meta_get, "pending_settlement"
            )
            text = f"{pending}\n\n{result.text}" if pending else result.text
            await asyncio.to_thread(self.store.meta_set, "pending_settlement", text)
            for entry_id in set(result.warned):
                await asyncio.to_thread(
                    self.store.update, entry_id, warned_at=now, updated_at=now
                )
            for entry_id in set(result.hinted):
                await asyncio.to_thread(
                    self.store.update, entry_id, hinted_at=now, updated_at=now
                )
            for entry_id in set(result.reviewed):
                await asyncio.to_thread(
                    self.store.update, entry_id, reviewed_at=now, updated_at=now
                )
            await self._push_settlement(result.text)
            logger.info("[diary] 凌晨结算完成，%d 条日记在册", len(entries))
        await asyncio.to_thread(
            self.store.meta_set, "last_settlement_date", now.strftime("%Y-%m-%d")
        )

    async def _push_settlement(self, text: str) -> None:
        """可选：把结算清单主动发到指定会话。"""
        target = str(self.cfg.get("settlement_target_umo", "") or "").strip()
        if not target:
            return
        try:
            import astrbot.api.message_components as Comp
            from astrbot.core.message.message_event_result import MessageChain

            await self.context.send_message(target, MessageChain([Comp.Plain(text)]))
        except Exception:
            logger.warning("[diary] 主动推送结算清单失败", exc_info=True)

    # ------------------------------------------------------------ 主动找你

    def _proactive_windows(self) -> list[tuple[int, int]]:
        """解析配置里的可发言时段，返回当天的分钟区间。"""
        windows: list[tuple[int, int]] = []
        raw = str(self.cfg.get("proactive_windows", "") or "")
        for part in raw.split(","):
            text = part.strip()
            if "-" not in text:
                continue
            start_text, end_text = text.split("-", 1)
            try:
                start_hour, start_minute = (
                    int(value) for value in start_text.strip().split(":", 1)
                )
                end_hour, end_minute = (
                    int(value) for value in end_text.strip().split(":", 1)
                )
            except Exception:
                continue
            windows.append((start_hour * 60 + start_minute, end_hour * 60 + end_minute))
        return windows

    def _in_proactive_window(self, now: datetime) -> bool:
        """现在是否落在允许主动开口的时段里。"""
        windows = self._proactive_windows()
        if not windows:
            return False
        minute = now.hour * 60 + now.minute
        for start, end in windows:
            if start <= end:
                if start <= minute < end:
                    return True
            elif minute >= start or minute < end:
                return True
        return False

    async def _pick_proactive_target(self) -> str:
        """决定这条消息发给谁：优先配置，否则取最近的私聊。"""
        configured = str(self.cfg.get("proactive_umo", "") or "").strip()
        if configured:
            return configured
        return await asyncio.to_thread(self.store.latest_private_umo)

    async def _proactive_loop(self) -> None:
        """每隔一段时间掷一次骰子，决定要不要主动找他。"""
        try:
            while not self._closing:
                await asyncio.sleep(
                    max(60, int(self.cfg.get("proactive_check_minutes", 10)) * 60)
                )
                if self._closing:
                    return
                try:
                    await self._maybe_proactive()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.error("[diary] 主动消息生成失败", exc_info=True)
        except asyncio.CancelledError:
            raise

    async def _maybe_proactive(self) -> None:
        """按时段、频率、静默间隔决定这一轮要不要发。"""
        if not self.cfg.get("enable", True) or not self.cfg.get(
            "proactive_enable", False
        ):
            return
        now = self._now()
        if not self._in_proactive_window(now):
            return

        umo = await self._pick_proactive_target()
        if not umo:
            return

        day_key = f"proactive:count:{now.strftime('%Y-%m-%d')}"
        sent_today = int(
            (await asyncio.to_thread(self.store.meta_get, day_key, "0") or "0")
        )
        if sent_today >= int(self.cfg.get("proactive_daily_cap", 2)):
            return

        last_at = parse(await asyncio.to_thread(self.store.meta_get, "proactive:last_at", ""))
        if last_at and now - last_at < timedelta(hours=2):
            return

        last_message = await asyncio.to_thread(self.store.last_message_at, umo)
        quiet_hours = float(self.cfg.get("proactive_min_gap_hours", 3))
        if last_message and now - last_message < timedelta(hours=quiet_hours):
            return

        if random.random() > float(self.cfg.get("proactive_chance", 0.25)):
            return

        text = await self._generate_proactive(umo, now)
        if not text:
            return

        try:
            await self.context.send_message(
                umo, MessageChain([Comp.Plain(text)])  # type: ignore[misc]
            )
        except Exception:
            logger.error("[diary] 主动消息发送失败", exc_info=True)
            return

        await asyncio.to_thread(
            self.store.add_message,
            umo=umo,
            session_name=await asyncio.to_thread(self._session_name_for, umo),
            role="assistant",
            sender_name="她",
            sender_id="",
            content=text,
            now=now,
        )
        await asyncio.to_thread(self.store.trim_messages, int(self.cfg.get("history_cache_size", 300)))
        await asyncio.to_thread(self.store.meta_set, day_key, str(sent_today + 1))
        await asyncio.to_thread(self.store.meta_set, "proactive:last_at", iso(now))
        logger.info("[diary] 主动发了一条消息（今天第 %d 条）", sent_today + 1)

    def _session_name_for(self, umo: str) -> str:
        """从消息缓存里推一个会话名字，推不到就用 umo。"""
        if umo.startswith("123:GroupMessage:"):
            return f"群 {umo.rsplit(':', 1)[-1]}"
        return "私聊" if "FriendMessage" in umo else umo

    async def _generate_proactive(self, umo: str, now: datetime) -> str:
        """用她的人设和最近的上下文，生成一句主动要说的话。"""
        if MessageChain is None or Comp is None:
            return ""
        try:
            provider = await self.context.get_using_provider_async(umo=umo)
        except Exception:
            provider = None
        if provider is None:
            logger.debug("[diary] 主动消息跳过：没有可用 Provider")
            return ""

        system_prompt = ""
        try:
            persona = await self.context.persona_manager.get_default_persona_v3(umo)
            if isinstance(persona, dict):
                system_prompt = str(persona.get("prompt") or "")
        except Exception:
            logger.debug("[diary] 读取人设失败，使用空系统提示", exc_info=True)

        messages = await asyncio.to_thread(self.store.recent_messages_for, umo, 12)
        context_lines = [history.line(message, now, 90) for message in messages]
        entries = await asyncio.to_thread(self.store.list_entries)
        picked = recall.select(entries, "", now, limit=2, recent_slots=2)
        diary_lines = [view.mood_view(entry, now) for entry in picked]

        prompt = (
            f"现在是 {now.strftime('%m月%d日 %H:%M')}，你自己待着，忽然想跟他说句话。\n\n"
            "【你们最近聊过】\n"
            + ("\n".join(context_lines) if context_lines else "（最近没怎么聊）")
            + "\n\n【你日记里的心情】\n"
            + ("\n".join(diary_lines) if diary_lines else "（这几天没写什么）")
            + "\n\n【要做的事】\n"
            "主动给他发一条消息，就像平时 QQ 聊天那样，一到两句话。\n"
            "- 可以说说你在做什么、忽然想到什么、问他一句，或者接着刚才的事说\n"
            "- 不要用“在吗”“干嘛呢”“有人吗”这种开场\n"
            "- 不要解释你为什么突然说话，不要提“主动”“系统”“记忆”这些词\n"
            "- 只输出要发出去的那一两句话，不要加引号、不要加说明"
        )

        try:
            response = await provider.text_chat(
                prompt=prompt, system_prompt=system_prompt, contexts=[]
            )
        except Exception:
            logger.error("[diary] 调用模型生成主动消息失败", exc_info=True)
            return ""
        return self._clean_proactive(str(getattr(response, "completion_text", "") or ""))

    def _clean_proactive(self, text: str) -> str:
        """清洗模型输出，太短、太长或带元叙述的都丢掉。"""
        cleaned = text.strip().strip('"“”')
        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        cleaned = " ".join(lines[:2]).strip()
        limit = max(40, int(self.cfg.get("proactive_max_chars", 120)))
        cleaned = cleaned[:limit].strip()
        if not cleaned:
            return ""
        banned = ("主动", "系统提示", "根据提示", "作为AI", "作为 AI", "记忆里")
        if any(word in cleaned for word in banned):
            return ""
        if cleaned.startswith(("在吗", "干嘛呢", "有人吗")):
            return ""
        return cleaned

    # ------------------------------------------------------------ 日记工具

    async def diary_write(
        self,
        event: AstrMessageEvent,
        content: str,
        tier: str = "normal",
        mood: str = "",
        unsaid: str = "",
        share: str = "",
    ) -> str:
        """把一件事写进日记。这是你长期记忆里最重的一层：写下来，以后还能翻到。

        值得写：有人对你说了重要的话、你被触动、答应了什么、第一次知道的事、
        想几年后还记得的小事。不要每句都写，也不要写成“今天聊了天”这种空话。

        Args:
            content(string): 日记正文，第一人称，写清楚谁说了什么、你当时怎么想。一两句就够。
            tier(string): 档位。normal=普通（7 天，小事）、important=重要（21 天）、unforgettable=刻骨铭心（90 天）。
            mood(string): 当时的心情，几个字，比如“心里有点沉”。可以不填。
            unsaid(string): 当时想说但没说出口的话。可以不填。
            share(string): 跨会话可见度。guarded=别的群只能看到模糊一行（默认）、open=别的群能看全文、secret=别的群不展开。

        Returns:
            写入结果，带 id。
        """
        text = " ".join(str(content or "").split()).strip()
        if len(text) < 2:
            return "没写成：正文太短了。"
        tier_key = tier_of(tier).key
        share_key = str(share or "").strip() or self._share_default()
        if share_key not in {"open", "guarded", "secret"}:
            share_key = self._share_default()
        now = self._now()
        entry = await asyncio.to_thread(
            self.store.create_entry,
            content=text[:2000],
            tier=tier_key,
            mood=" ".join(str(mood or "").split())[:60],
            unsaid=" ".join(str(unsaid or "").split())[:200],
            share=share_key,
            origin_umo=event.unified_msg_origin,
            origin_name=self._session_name(event),
            now=now,
        )
        definition = TIERS[tier_key]
        return (
            f"写下了：id={entry.id} · {definition.label} · 记 {definition.base_days} 天。"
            f"（{view.date_label(entry.created_at, now)}，{self._session_name(event)}）"
        )

    async def diary_list(
        self, event: AstrMessageEvent, status: str = "active", tier: str = "", limit: int = 10
    ) -> str:
        """翻日记列表。只给模糊的一行：档位、日期、心情、短标题、id。

        Args:
            status(string): active=正在记的、shelved=搁着的、deleted=回收站。默认 active。
            tier(string): 只看某一档，留空看全部。
            limit(number): 最多几条，默认 10。

        Returns:
            模糊视图列表。
        """
        now = self._now()
        status_key = str(status or "active").strip()
        tier_key = tier_of(tier).key if str(tier or "").strip() else ""
        if status_key == "deleted":
            entries = await asyncio.to_thread(self.store.list_deleted, max(1, min(50, int(limit))))
        elif status_key == "shelved":
            entries = await asyncio.to_thread(
                self.store.list_entries, statuses=("shelved",), tier=tier_key, limit=max(1, min(50, int(limit)))
            )
        else:
            entries = await asyncio.to_thread(
                self.store.list_entries, statuses=("active",), tier=tier_key, limit=max(1, min(50, int(limit)))
            )
        if not entries:
            return "这一栏是空的。"
        lines = [view.fuzzy_line(entry, now) for entry in entries]
        return "\n".join(f"- {line}" for line in lines)

    async def diary_expand(self, event: AstrMessageEvent, id: str) -> str:
        """展开一条日记看全文。展开不算留住，不会延长寿命。

        Args:
            id(string): 日记 id（模糊视图里 id= 后面那串）。

        Returns:
            全文；跨会话且标了只自己留着的会收窄。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        if entry.status == "deleted":
            return "这条已经划掉了，在回收站里。"
        return view.expand(entry, self._now(), same_session=self._same_session(event, entry))

    async def diary_extend(self, event: AstrMessageEvent, id: str) -> str:
        """给一条日记延长寿命（普通 +3 天、重要 +7 天、刻骨铭心 +30 天）。同一天只算一次。

        Args:
            id(string): 日记 id。

        Returns:
            延长结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        if entry.status == "deleted":
            return "这条已经划掉了，先拿出来再延长。"
        today = self._today()
        if entry.last_extend_on == today:
            return "今天已经给她延长过一次了，明天再说吧。"
        definition = tier_of(entry.tier)
        now = self._now()
        new_expiry = entry.expires_at + timedelta(days=definition.extend_days)
        await asyncio.to_thread(
            self.store.update,
            entry.id,
            extend_days=entry.extend_days + definition.extend_days,
            extend_count=entry.extend_count + 1,
            last_extend_on=today,
            expires_at=new_expiry,
            updated_at=now,
        )
        left = max(0, int((new_expiry - now).total_seconds() // 86400))
        return (
            f"延长了 +{definition.extend_days} 天，现在还剩 {left} 天"
            f"（新到期：{new_expiry.month}月{new_expiry.day}日）。"
        )

    async def diary_upgrade(self, event: AstrMessageEvent, id: str) -> str:
        """把日记升一档：普通→重要→刻骨铭心。按新档位的初始寿命重新算，不在旧寿命上叠加。

        Args:
            id(string): 日记 id。

        Returns:
            升档结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        current = tier_of(entry.tier)
        if not current.upgrade_to:
            return f"这已经是最高档（{current.label}）了。"
        target = tier_of(current.upgrade_to)
        now = self._now()
        new_expiry = expires_at(entry.created_at, target.key, entry.extend_days)
        await asyncio.to_thread(
            self.store.update, entry.id, tier=target.key, expires_at=new_expiry, updated_at=now
        )
        return f"升到「{target.label}」了，按 {target.base_days} 天重算，到期 {new_expiry.month}月{new_expiry.day}日。"

    async def diary_downgrade(self, event: AstrMessageEvent, id: str) -> str:
        """把日记降一档：刻骨铭心→重要→普通。按新档位的初始寿命重新算。

        Args:
            id(string): 日记 id。

        Returns:
            降档结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        current = tier_of(entry.tier)
        if not current.downgrade_to:
            return f"这已经是最低档（{current.label}）了。"
        target = tier_of(current.downgrade_to)
        now = self._now()
        new_expiry = expires_at(entry.created_at, target.key, entry.extend_days)
        await asyncio.to_thread(
            self.store.update, entry.id, tier=target.key, expires_at=new_expiry, updated_at=now
        )
        return f"降到「{target.label}」了，按 {target.base_days} 天重算，到期 {new_expiry.month}月{new_expiry.day}日。"

    async def diary_shelve(self, event: AstrMessageEvent, id: str, reason: str = "fear") -> str:
        """把一条日记搁着，先不面对。

        Args:
            id(string): 日记 id。
            reason(string): fear=不敢看（冻结寿命，不再扣时间）、bored=没兴趣（照常衰减）。默认 fear。

        Returns:
            搁着的结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        if entry.status == "deleted":
            return "这条已经划掉了。"
        reason_key = str(reason or "fear").strip()
        if reason_key not in {"fear", "bored"}:
            reason_key = "fear"
        now = self._now()
        await asyncio.to_thread(
            self.store.update,
            entry.id,
            status="shelved",
            shelve_reason=reason_key,
            shelved_at=now,
            updated_at=now,
        )
        label = "不敢看" if reason_key == "fear" else "没兴趣"
        tail = "时间先停在这儿" if reason_key == "fear" else "时间照常走"
        return f"搁着了（{label}），{tail}。想拿出来随时可以。"

    async def diary_unshelve(self, event: AstrMessageEvent, id: str) -> str:
        """把搁着的日记拿出来，重新面对。

        Args:
            id(string): 日记 id。

        Returns:
            拿出来的结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        if entry.status != "shelved":
            return "这条本来就没搁着。"
        now = self._now()
        new_expiry = entry.expires_at
        if entry.shelve_reason == "fear" and entry.shelved_at is not None:
            new_expiry = entry.expires_at + (now - entry.shelved_at)
        await asyncio.to_thread(
            self.store.update,
            entry.id,
            status="active",
            shelve_reason="",
            shelved_at="",
            expires_at=new_expiry,
            updated_at=now,
        )
        left = max(0, int((new_expiry - now).total_seconds() // 86400))
        return f"拿出来了，还剩 {left} 天。"

    async def diary_blur(self, event: AstrMessageEvent, id: str, content: str) -> str:
        """把一条日记的正文改写（记糊）。原文会留底，不算删除。

        Args:
            id(string): 日记 id。
            content(string): 改写后的正文。

        Returns:
            改写结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        text = " ".join(str(content or "").split()).strip()
        if len(text) < 2:
            return "改写内容太短了。"
        now = self._now()
        await asyncio.to_thread(
            self.store.add_revision, entry.id, "content", entry.content, text[:2000], now
        )
        await asyncio.to_thread(
            self.store.update, entry.id, content=text[:2000], updated_at=now
        )
        return "改写了，原来的留了底。"

    async def diary_delete(self, event: AstrMessageEvent, id: str) -> str:
        """划掉一条日记（软删除，进回收站，不真删）。

        Args:
            id(string): 日记 id。

        Returns:
            划掉的结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        if entry.status == "deleted":
            return "这条已经在回收站了。"
        now = self._now()
        await asyncio.to_thread(
            self.store.update, entry.id, status="deleted", deleted_at=now, updated_at=now
        )
        return "划掉了，放进回收站，数据还留着。"

    async def diary_annotate(
        self, event: AstrMessageEvent, id: str, mood: str = "", unsaid: str = ""
    ) -> str:
        """给日记补写心情，或补上当时没说出口的话。

        Args:
            id(string): 日记 id。
            mood(string): 当时的心情。可以不填。
            unsaid(string): 当时没说出口的话。可以不填。

        Returns:
            补写结果。
        """
        entry = self._entry_or_none(id)
        if entry is None:
            return "没找到这条日记。"
        fields: dict[str, Any] = {}
        now = self._now()
        if str(mood or "").strip():
            fields["mood"] = " ".join(str(mood).split())[:60]
            await asyncio.to_thread(
                self.store.add_revision, entry.id, "mood", entry.mood, fields["mood"], now
            )
        if str(unsaid or "").strip():
            fields["unsaid"] = " ".join(str(unsaid).split())[:200]
            await asyncio.to_thread(
                self.store.add_revision, entry.id, "unsaid", entry.unsaid, fields["unsaid"], now
            )
        if not fields:
            return "没给内容，什么也没补。"
        fields["updated_at"] = now
        await asyncio.to_thread(self.store.update, entry.id, **fields)
        return "补好了。"

    async def diary_days(self, event: AstrMessageEvent, days: int = 7) -> str:
        """按天数翻日记：只看最近这几天写下的，只给心情和日期。

        Args:
            days(number): 往前翻几天，默认 7。

        Returns:
            这一段时间的心情列表。
        """
        now = self._now()
        span = max(1, min(365, int(days)))
        entries = await asyncio.to_thread(
            self.store.entries_created_since, days_ago(now, span), 100
        )
        if not entries:
            return f"最近 {span} 天没有写日记。"
        lines = [view.mood_view(entry, now) for entry in entries]
        return f"最近 {span} 天：\n" + "\n".join(f"- {line}" for line in lines)

    async def diary_history(self, event: AstrMessageEvent, keyword: str = "", limit: int = 16) -> str:
        """翻最近的聊天缓存（跨群、跨私聊），找某件事是在哪说的。

        Args:
            keyword(string): 想找的词。留空就给最近的。
            limit(number): 最多几条，默认 16。

        Returns:
            聊天记录片段。
        """
        now = self._now()
        cap = max(1, min(int(self.cfg.get("history_query_limit", 16)), max(1, int(limit))))
        messages = await asyncio.to_thread(self.store.recent_messages, 1000)
        if not messages:
            return "缓存里还没有消息。"
        picked = history.query(messages, str(keyword or ""), cap, now)
        lines = [history.line(message, now) for message in picked]
        return "\n".join(lines)

    async def send_sticker(self, event: AstrMessageEvent, category: str) -> str:
        """发一张表情包。只发图片、不带文字，想说的话仍然写在回复正文里。

        Args:
            category(string): 分类键，例如 happy、sad、confused、angry、food、sleep、work、greeting、tech、portrait、teasing、affection、money。

        Returns:
            发送结果。
        """
        if Comp is None or MessageChain is None:
            return "当前环境不支持发表情包。"
        plugin_data = self.data_dir.parent
        pack_root = plugin_data / "meme_manager" / "packs"
        pack_id = ""
        try:
            rules = json.loads(
                (plugin_data / "meme_manager" / "selection_rules.json").read_text(
                    encoding="utf-8"
                )
            )
            for rule in rules.get("rules", []):
                if str(rule.get("scope") or "") == "default":
                    pack_id = str(rule.get("pack_id") or "")
        except Exception:
            logger.debug("[diary] 读取表情包使用规则失败", exc_info=True)
        if not pack_id:
            pack_id = "deepseek-fanart-meme-pack"

        memes_root = pack_root / pack_id / "memes"
        key = str(category or "").strip()
        folder = memes_root / key
        if not folder.is_dir():
            categories = (
                sorted(p.name for p in memes_root.iterdir() if p.is_dir())
                if memes_root.is_dir()
                else []
            )
            return "没有这个分类。可用分类：" + "、".join(categories)

        files = [
            p
            for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
        ]
        if not files:
            return "这个分类暂时没有图。"
        chosen = random.choice(files)
        try:
            await self.context.send_message(
                event.unified_msg_origin,
                MessageChain([Comp.Image.fromFileSystem(str(chosen))]),
            )
        except Exception:
            logger.error("[diary] 发送表情包失败", exc_info=True)
            return "图片发送失败。"
        return f"已发送一张 {key} 表情。"

    # ------------------------------------------------------------ 管理命令


    async def diary_stats(self, event: AstrMessageEvent):
        """[管理员] 看日记与缓存的规模。"""
        counts = await asyncio.to_thread(self.store.counts)
        cached = await asyncio.to_thread(self.store.message_count)
        last = await asyncio.to_thread(self.store.meta_get, "last_settlement_date")
        yield event.plain_result(
            f"日记：在记 {counts.get('active', 0)} 条 · 搁着 {counts.get('shelved', 0)} 条 · "
            f"回收站 {counts.get('deleted', 0)} 条\n"
            f"消息缓存：{cached} 条 · 上次结算：{last or '还没跑过'}\n"
            f"数据库：{self.data_dir / 'diary.db'}"
        )

    async def diary_recycle(self, event: AstrMessageEvent):
        """[管理员] 列出回收站里的日记。"""
        now = self._now()
        entries = await asyncio.to_thread(self.store.list_deleted, 30)
        if not entries:
            yield event.plain_result("回收站是空的。")
            return
        lines = [view.fuzzy_line(entry, now) for entry in entries]
        yield event.plain_result("回收站：\n" + "\n".join(f"- {line}" for line in lines))

    async def diary_restore(self, event: AstrMessageEvent, entry_id: str = ""):
        """[管理员] 把回收站里的某条恢复。"""
        entry = self._entry_or_none(entry_id)
        if entry is None:
            yield event.plain_result("没找到这条日记。")
            return
        now = self._now()
        await asyncio.to_thread(
            self.store.update, entry.id, status="active", deleted_at="", updated_at=now
        )
        yield event.plain_result(f"恢复了 {entry.id}。")

    async def diary_purge(self, event: AstrMessageEvent, entry_id: str = ""):
        """[管理员] 从回收站彻底删掉某条。"""
        entry = self._entry_or_none(entry_id)
        if entry is None:
            yield event.plain_result("没找到这条日记。")
            return
        await asyncio.to_thread(self.store.purge, entry.id)
        yield event.plain_result(f"彻底删掉了 {entry.id}。")

    async def diary_export(self, event: AstrMessageEvent):
        """[管理员] 把全部日记导出成 JSON。"""
        entries = await asyncio.to_thread(self.store.list_entries, statuses=("active", "shelved", "deleted"))
        payload = [
            {
                "id": entry.id,
                "tier": entry.tier,
                "content": entry.content,
                "mood": entry.mood,
                "unsaid": entry.unsaid,
                "share": entry.share,
                "created_at": entry.created_at.isoformat(),
                "expires_at": entry.expires_at.isoformat(),
                "status": entry.status,
                "origin_name": entry.origin_name,
            }
            for entry in entries
        ]
        target = self.data_dir / f"diary-export-{self._now().strftime('%Y%m%d-%H%M%S')}.json"
        await asyncio.to_thread(
            target.write_text, json.dumps(payload, ensure_ascii=False, indent=2), "utf-8"
        )
        yield event.plain_result(f"导出 {len(payload)} 条：{target}")

    async def diary_settle_now(self, event: AstrMessageEvent):
        """[管理员] 立刻跑一次凌晨结算（不等到点）。"""
        await self._run_settlement()
        pending = await asyncio.to_thread(self.store.meta_get, "pending_settlement")
        yield event.plain_result(pending or "这次没有要报的。")

    async def diary_proactive_now(self, event: AstrMessageEvent):
        """[管理员] 立刻让她主动发一条，用来试效果。"""
        if MessageChain is None or Comp is None:
            yield event.plain_result("当前环境不支持主动发送。")
            return
        umo = await self._pick_proactive_target()
        if not umo:
            yield event.plain_result("还没找到私聊会话，先聊两句再来。")
            return
        text = await self._generate_proactive(umo, self._now())
        if not text:
            yield event.plain_result("这次没生成出来，看下日志里的 [diary] 报错。")
            return
        await self.context.send_message(umo, MessageChain([Comp.Plain(text)]))
        yield event.plain_result(f"发出去了：{text}")
