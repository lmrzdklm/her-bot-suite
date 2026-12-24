"""身份与规则封存子插件。

核心规则不再只躺在长程记忆的 prompt_injections 表里任人改写，而是：
- 由本插件持有封存档案（archive.json + sha256 校验），每次请求注入系统提示词；
- 角色只能用 propose_identity_rule 申报新特质进待审队列，批不批由主人命令决定；
- 档案被改动时自动回退到上一份校验通过的副本并记入 denials；
- 受保护的规则名若又出现在长程记忆规则表里，自动禁用，避免被重复/覆盖注入。
"""

from __future__ import annotations

import json
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.command import GreedyStr
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_data_path,
)

from .guard import MARKER, GuardStore


def _log(msg: str) -> None:
    try:
        logger.info("%s", msg)
    except Exception:
        pass


class IdentityGuardPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.cfg = config or {}
        self.shadow = bool(self.cfg.get("shadow", False)) if self.cfg else False
        data_root = Path(get_astrbot_data_path())
        data_dir = data_root / "plugin_data" / "astrbot_plugin_identity_guard"
        db = (
            data_root
            / "plugin_data"
            / "astrbot_plugin_long_memory_agent"
            / "memory.db"
        )
        self.store = GuardStore(data_dir, memory_db=db, log=_log)
        status = self.store.load()
        _log(f"[identity-guard] 启动：状态={status}，封存规则 {len(self.store.rules)} 条，shadow={self.shadow}")

    @staticmethod
    def _owner_ids() -> set[str]:
        """与 owner_config 同源：读 cmd_config.json 的 admins_id 主人名单。"""
        try:
            path = Path(get_astrbot_config_path()) / "cmd_config.json"
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            raw = data.get("admins_id") if isinstance(data, dict) else None
            return {str(x).strip() for x in (raw or []) if str(x).strip()}
        except Exception:
            return set()

    def _is_owner(self, event: AstrMessageEvent) -> bool:
        """2026-12-24 联动：审批/查看权限统一走 owner_config 的 admins_id。

        主人名单读不到时退回 AstrBot 自带的 ADMIN 判定，避免配置异常把主人锁在门外。
        """
        owners = self._owner_ids()
        sender = str(event.get_sender_id() or "").strip()
        if owners:
            return sender in owners
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    @staticmethod
    def _owner_only(event: AstrMessageEvent):
        return event.plain_result(
            "只有主人（cmd_config.json 的 admins_id）可以查看或审批封存规则。"
        )

    @filter.on_astrbot_loaded(priority=900)
    async def on_loaded(self) -> None:
        self.store.load()
        self.store.check_db_drift(force=True)

    @filter.on_llm_request(priority=900)
    async def inject_sealed_rules(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        self.store.check_db_drift()
        text = self.store.injection_text()
        if not text:
            return
        if self.shadow:
            self.store.shadow_record(text)
            return
        prompt = req.system_prompt or ""
        if MARKER in prompt:
            return
        req.system_prompt = (prompt + "\n\n" + text).strip()

    @filter.llm_tool()
    async def propose_identity_rule(
        self,
        event: AstrMessageEvent,
        trait: str,
        reason: str = "",
        example: str = "",
    ) -> str:
        """给自己申报一条新规矩（只进待审队列，不能直接改封存规则）。

        Args:
            trait(string): 特质句，按「当……时，我会……，因为……」的格式写
            reason(string): 为什么要立这条规矩
            example(string): 一个真实发生过的例子
        """
        return self.store.propose(trait, reason, example)

    @filter.command_group("identity")
    def identity_group(self):
        """主人查看/审批封存规则：identity list|pending|approve <id>|reject <id>|verify"""

    @identity_group.command("list")
    async def cmd_list(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield self._owner_only(event)
            return
        rules = self.store.valid_rules()
        if not rules:
            yield event.plain_result("封存规则为空（未初始化或档案异常）")
            return
        lines = [f"封存规则 {len(rules)} 条 · 状态 {self.store.status}"]
        for r in rules:
            lines.append(f"- {r.get('name')}（{len(str(r.get('content','')))} 字）")
        yield event.plain_result("\n".join(lines))

    @identity_group.command("verify")
    async def cmd_verify(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield self._owner_only(event)
            return
        status = self.store.load()
        yield event.plain_result(
            f"校验结果：{status}，规则 {len(self.store.rules)} 条"
            + ("（已从备份恢复，并记入越权记录）" if status == "tampered" else "")
        )

    @identity_group.command("pending")
    async def cmd_pending(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield self._owner_only(event)
            return
        items = [p for p in self.store.pending_items() if p.get("status") == "pending"]
        if not items:
            yield event.plain_result("没有待审批的申报")
            return
        lines = ["待审批申报："]
        for p in items:
            lines.append(
                f"{p.get('id')} | {p.get('trait')} | {p.get('reason') or '-'} | {p.get('example') or '-'}"
            )
        yield event.plain_result("\n".join(lines))

    @identity_group.command("approve")
    async def cmd_approve(self, event: AstrMessageEvent, pid: str):
        if not self._is_owner(event):
            yield self._owner_only(event)
            return
        by = f"owner:{str(event.get_sender_id() or '').strip()}"
        yield event.plain_result(self.store.resolve(str(pid).strip(), True, by=by))

    @identity_group.command("reject")
    async def cmd_reject(self, event: AstrMessageEvent, pid: str):
        if not self._is_owner(event):
            yield self._owner_only(event)
            return
        by = f"owner:{str(event.get_sender_id() or '').strip()}"
        yield event.plain_result(self.store.resolve(str(pid).strip(), False, by=by))
