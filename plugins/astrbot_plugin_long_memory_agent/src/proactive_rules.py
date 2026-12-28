"""主动节奏策略（rhythm / rate policy）——纯规则、零模型调用。

2026-11-28 借自 menglimi/astrbot_plugin_private_companion 的「频率与礼貌」一整套，
按「纯规则」重写，不引入任何模型成本：

- 空闲门 idle_gate：刚有互动（收到消息 / 刚主动找过）后至少 N 秒才能再主动；
- 未回复软降频：对方没回时基础间隔 × 最多 max_backoff，间隔越拉越长但**不永久停发**；
  到 pause_after 条未回复后仍按降频节奏继续（2026-12-28 借用 private_companion：
  「未回应只逐步放大主动间隔，不要把软降频误当成硬停发」），语气另由
  low_pressure_hint() 收敛为「一句低压、完整、不追问」；
- 收尾静默：连续主动联系 closing_after 次仍未回 → 静默 closing_silence 秒（防自说自话）；
- 额度按「投递」计：attempt 失败/跳过不占额度（delivered_today 只数真发出去的）；
- 确定性抽样：hash(作用域+机会id+用途+日期)，同一机会不每 tick 重掷，避免抖动；
- 发前复核：发送前再算一次来源 token（`source_token()`），变了就拒发，防按旧快照发。

状态落盘 proactive_rules.json（每作用域一份计数）。主入口：
    rules.note_inbound(scope)           # 收到对方消息时
    rules.note_sent(scope, delivered)   # 主动发出后（成功才算投递）
    rules.check(scope, base_interval)   # 发送前 → (allow, reason, next_at)
    rules.sample(scope, opp_id, p)      # 确定性掷骰子
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

try:  # 统一走插件时区（存 UTC、看本地）；取不到就退回系统时区
    from . import timeutil as _timeutil
except Exception:  # pragma: no cover
    _timeutil = None

# 跨作用域的全局计数（今天最后一条收/发在任何地方都算）
GLOBAL = "*"


class ProactiveRules:
    """按作用域记录「上次收/发、连续未回复、静默到什么时候」。"""

    def __init__(
        self,
        base_dir: Path | str,
        *,
        idle_gate: float = 60.0,
        max_backoff: float = 2.2,
        backoff_step: float = 0.4,
        pause_after: int = 3,
        closing_after: int = 2,
        closing_silence: float = 45 * 60.0,
        state_name: str = "proactive_rules.json",
    ) -> None:
        self.base = Path(base_dir)
        self.path = self.base / state_name
        self.idle_gate = float(idle_gate)
        self.max_backoff = float(max_backoff)
        self.backoff_step = float(backoff_step)
        self.pause_after = int(pause_after)
        self.closing_after = int(closing_after)
        self.closing_silence = float(closing_silence)
        self._data: dict[str, Any] = {}
        self._load()

    # ---------- 持久化 ----------
    def _load(self) -> None:
        try:
            if self.path.exists():
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self._data = {}

    def _save(self) -> None:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    @staticmethod
    def _today() -> str:
        if _timeutil is not None:
            try:
                return _timeutil.now().strftime("%Y-%m-%d")
            except Exception:
                pass
        return time.strftime("%Y-%m-%d")

    @classmethod
    def _day_key(cls, ts: float | None = None) -> str:
        """给定 epoch 时按插件时区取日期；不给就用现在（抽样/日切共用）。"""
        if ts is not None:
            try:
                from datetime import datetime as _dt

                zone = _timeutil.zone() if _timeutil is not None else None
                return _dt.fromtimestamp(float(ts), tz=zone).strftime("%Y-%m-%d")
            except Exception:
                pass
        return cls._today()

    def _scope(self, scope: str) -> dict[str, Any]:
        key = str(scope or GLOBAL)
        today = self._today()
        row = self._data.get(key)
        if not isinstance(row, dict) or row.get("day") != today:
            row = {
                "day": today,
                "last_inbound": 0.0,
                "last_sent": 0.0,
                "unanswered": 0,      # 连续主动找过、对方还没回的次数
                "sent_streak": 0,     # 连续主动联系次数（含已回的）
                "silence_until": 0.0,
                "delivered_today": 0,
                "attempts_today": 0,
                "last_reason": "",
                "last_next_at": 0.0,
            }
            self._data[key] = row
        return row

    # ---------- 记录 ----------
    def note_inbound(self, scope: str, ts: float | None = None,
                     reset_global: bool = True) -> None:
        """收到对方（真人）消息：清掉未回复/收尾静默计数。

        群聊里的消息只清本群行；GLOBAL 只更新「刚有互动」（空闲门用），
        `reset_global=False` 时**不**清 GLOBAL 的 unanswered/silence——
        否则群里别人聊天会把「找主人没被回」的未回复计数冲掉。
        """
        now = float(ts if ts is not None else time.time())
        for key in {str(scope or GLOBAL)}:
            row = self._scope(key)
            row["last_inbound"] = now
            row["unanswered"] = 0
            row["sent_streak"] = 0
            row["silence_until"] = 0.0
            row["last_next_at"] = 0.0
        grow = self._scope(GLOBAL)
        grow["last_inbound"] = now
        if reset_global:
            grow["unanswered"] = 0
            grow["sent_streak"] = 0
            grow["silence_until"] = 0.0
            grow["last_next_at"] = 0.0
        self._save()

    def note_sent(self, scope: str, delivered: bool = True,
                  ts: float | None = None, touch_global: bool = True) -> None:
        """主动发出后调用。failed/跳过 → delivered=False，不占额度、不计数。

        touch_global=False 用于群聊主动：只记这个群，不污染私聊/idle 的全局节奏。
        """
        now = float(ts if ts is not None else time.time())
        keys = {str(scope or GLOBAL)}
        if touch_global:
            keys.add(GLOBAL)
        for key in keys:
            row = self._scope(key)
            row["attempts_today"] = int(row.get("attempts_today", 0)) + 1
            if not delivered:
                self._save()
                continue
            row["last_sent"] = now
            row["delivered_today"] = int(row.get("delivered_today", 0)) + 1
            row["unanswered"] = int(row.get("unanswered", 0)) + 1
            row["sent_streak"] = int(row.get("sent_streak", 0)) + 1
            # 连续主动联系 N 次还没回 → 进 45 分钟静默。
            # 这里**不清** unanswered：静默只是短冷却，之后要升级成 unanswered_pause
            # （长暂停）；而 pause 本身是有限时长的（到点允许探一句、计数降一档），
            # 所以不会出现「静默结束仍被永久挡住」。
            if int(row["sent_streak"]) >= self.closing_after:
                row["silence_until"] = now + self.closing_silence
                row["sent_streak"] = 0
        self._save()

    # ---------- 判断 ----------
    def status(self, scope: str) -> dict[str, Any]:
        """只读快照（2026-12-03 目的机制·风险维要用连续未回复次数等信号）。

        返回当前作用域这一行的浅拷贝；取不到就返回空 dict，绝不抛异常。
        """
        try:
            return dict(self._scope(str(scope or GLOBAL)))
        except Exception:
            return {}

    def check(self, scope: str, base_interval: float = 3 * 3600.0,
              now: float | None = None) -> tuple[bool, str, float]:
        """发送前检查。返回 (能不能发, 原因码, 下次最早可发时间)。"""
        now = float(now if now is not None else time.time())
        row = self._scope(str(scope or GLOBAL))
        row["last_reason"] = ""
        row["last_next_at"] = 0.0
        silence_until = float(row.get("silence_until", 0.0) or 0.0)
        if silence_until > now:
            return self._verdict(row, False, "closing_silence", silence_until)
        last_inbound = float(row.get("last_inbound", 0.0) or 0.0)
        if last_inbound and now - last_inbound < self.idle_gate:
            return self._verdict(row, False, "idle_gate", last_inbound + self.idle_gate)
        unanswered = int(row.get("unanswered", 0) or 0)
        # 2026-12-28：未回复只做软降频（间隔因子随未回复次数增长、封顶 max_backoff），
        # 不再到 pause_after 就硬暂停/把计数降档。对方一直没回时仍按拉长后的间隔
        # 偶尔探一句，同时由 low_pressure_hint 把内容收敛成低压一句。
        factor = min(self.max_backoff, 1.0 + self.backoff_step * unanswered)
        interval = max(0.0, float(base_interval)) * factor
        last_sent = float(row.get("last_sent", 0.0) or 0.0)
        if last_sent and now - last_sent < interval:
            return self._verdict(row, False, "backoff", last_sent + interval)
        return self._verdict(row, True, "ok", 0.0)

    def low_pressure_hint(self, scope: str = GLOBAL) -> str:
        """连续未回复时的语气收敛提示（给主动消息生成端拼到 hint 里）。

        没未回复 → 空字符串；未回复较少 → 放轻、不催；达到 pause_after → 一句低压、
        完整、不追问、不要求回应（借 private_companion 的「未回应只影响语气和长度」）。
        """
        try:
            row = self._scope(str(scope or GLOBAL))
            unanswered = int(row.get("unanswered", 0) or 0)
        except Exception:
            unanswered = 0
        if unanswered <= 0:
            return ""
        if unanswered < self.pause_after:
            return (f"（对方已经连续 {unanswered} 次没回：语气放轻，不催不追问，"
                    f"这次只说一句完整的话。）")
        return (f"（对方已经连续 {unanswered} 次没回：这次只说一句低压、完整的话，"
                f"绝不追问、不要求回应，也别提对方没回这件事。）")

    def _verdict(self, row: dict[str, Any], allow: bool, reason: str,
                 next_at: float) -> tuple[bool, str, float]:
        row["last_reason"] = reason
        row["last_next_at"] = float(next_at or 0.0)
        self._save()
        return allow, reason, float(next_at or 0.0)

    # ---------- 抽样 ----------
    def sample(self, scope: str, opportunity_id: str, purpose: str = "",
               p: float = 0.45, now: float | None = None) -> bool:
        """确定性抽样：同一 (作用域, 机会, 用途, 日期) 每次都掷出同一个结果。"""
        day = self._day_key(now)
        seed = f"{scope}|{opportunity_id}|{purpose}|{day}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
        roll = int(digest, 16) / float(0xFFFFFFFFFFFF)
        return roll < max(0.0, min(1.0, float(p)))

    # ---------- 发前复核 ----------
    @staticmethod
    def source_token(**parts: Any) -> str:
        """把「这次要发的依据」压成一个短 token，发前再算一次比对。"""
        raw = "|".join(f"{k}={str(v)[:40]}" for k, v in sorted(parts.items()))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]

    # ---------- 展示 ----------
    def snapshot(self, scope: str | None = None) -> dict[str, Any]:
        if scope is not None:
            return dict(self._scope(str(scope or GLOBAL)))
        return {k: dict(v) for k, v in self._data.items() if isinstance(v, dict)}

    def human_summary(self, scope: str = GLOBAL, now: float | None = None) -> str:
        now = float(now if now is not None else time.time())
        row = self._scope(str(scope or GLOBAL))
        bits: list[str] = []
        silence_until = float(row.get("silence_until", 0) or 0)
        if silence_until > now:
            mins = int((silence_until - now) / 60)
            bits.append(f"收尾静默还{max(mins, 1)}分钟")
        unanswered = int(row.get("unanswered", 0) or 0)
        if unanswered:
            bits.append(f"连续未回复{unanswered}次")
        last_inbound = float(row.get("last_inbound", 0) or 0)
        if last_inbound:
            bits.append(f"上次收到消息{int((now - last_inbound) / 60)}分钟前")
        last_sent = float(row.get("last_sent", 0) or 0)
        if last_sent:
            bits.append(f"上次主动{int((now - last_sent) / 60)}分钟前")
        bits.append(f"今日投递{int(row.get('delivered_today', 0) or 0)}次"
                    f"/尝试{int(row.get('attempts_today', 0) or 0)}次")
        return "，".join(bits)
