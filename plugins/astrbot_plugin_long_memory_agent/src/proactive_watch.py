"""主动候选与拦截原因（可观测）。

2026-11-28 借自 menglimi/astrbot_plugin_private_companion 的
「主动候选 → 逐级拦截 → 发送前复核」可观测链路，纯规则、零模型成本：

- 每次心跳/主动发送前，先建一个候选（source/kind/detail）；
- 每个拦截点记录拒绝原因（安静时段/额度/冷却/名单外/没抽中/发送失败…）；
- 落盘 proactive_log.jsonl（追加，超量自动裁剪一行）= 完整轨迹，
  proactive_stats.json = 当日按来源/原因计数，给 /longmem proactive 看。

这样「她为什么没说话 / 为什么说了」都能查到，而不是只有黑盒。

2026-11-28 01:xx 升级（P0-2）：每条记录补四个结构字段，和来源插件的
`stage + outcome + reason_code + next_at` 对齐，并带发送回执：
- stage: permission / settings / sleep / rhythm / source / dedup / validation / delivery
- outcome: accepted / rejected / blocked / skipped / pending / failed
- reason_code: 机器可读（quiet/budget/cooldown/backoff/idle_gate/…）
- next_at: 这个候选下次最早什么时候可以再评估（0 表示不适用）
- receipt: accepted / delivered / not_sent / unknown（发送后回执，未知不重发）
旧调用不受影响：record(cand, ok, reason, extra) 仍可用，新字段自动推断。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

try:  # 日切统一走插件时区（云端 OS 是 UTC，用 date.today() 会早 8 点清零）
    from . import timeutil as _timeutil
except Exception:  # pragma: no cover
    _timeutil = None

# 拦截原因 → 人话（展示用）
REASON_LABELS = {
    "ok": "发出去了",
    "quiet": "安静时段/全局静默",
    "blockade": "风控封锁期",
    "budget": "每小时动作额度用完",
    "cooldown": "冷却期",
    "inactive": "会话太久没动静",
    "scope": "不在群白名单/私聊必回名单外",
    "private": "私聊必回名单外",
    "recent": "刚聊过，不用打扰",
    "dedupe": "同话题刚回过",
    "random": "概率没抽中",
    "busy": "日程在忙/睡觉",
    "empty": "没有候选",
    "send_fail": "发送失败",
    "error": "异常",
    # 2026-11-28 新增：主动节奏策略的拦截原因
    "idle_gate": "刚有互动，还没到空闲门",
    "backoff": "对方没回，间隔自动拉长",
    "unanswered_pause": "连续没回，暂停主动",
    "closing_silence": "主动太多次没回，收尾静默中",
    "life": "当前生活档位不适合主动",
    "stale_source": "发前复核失败（依据已变）",
    "delivery": "投递",
    # 2026-12-03 目的机制 P1（借 SurfCore purpose-engine）
    "risk": "风险维判定这轮别开口",
    "carrier_busy": "载体都在冷却（互斥）",
    "no_receipt": "主动发出后超时没回执",
    "empty_wake": "空醒：没有新材料",
}

# stage 取值（与来源插件对齐）
STAGES = ("permission", "settings", "sleep", "rhythm", "source",
          "dedup", "validation", "delivery")

# 原因码 → 默认 stage（旧调用没传 stage 时用）
_REASON_STAGE = {
    "quiet": "permission", "blockade": "permission", "scope": "permission",
    "private": "permission",
    "budget": "settings", "cooldown": "settings", "life": "settings",
    "sleep": "sleep", "busy": "sleep",
    "idle_gate": "rhythm", "backoff": "rhythm", "unanswered_pause": "rhythm",
    "closing_silence": "rhythm",
    "random": "source", "empty": "source", "inactive": "source",
    "recent": "dedup", "dedupe": "dedup",
    "stale_source": "validation",
    "send_fail": "delivery", "error": "delivery", "delivery": "delivery",
    "risk": "validation", "carrier_busy": "rhythm", "no_receipt": "delivery",
    "empty_wake": "source",
}

# 这些原因算「被挡住」（blocked），其他算「跳过」（skipped）
_BLOCK_REASONS = {"quiet", "blockade", "scope", "private", "budget",
                  "cooldown", "sleep", "closing_silence", "unanswered_pause",
                  "life", "stale_source", "idle_gate", "backoff",
                  "risk", "carrier_busy"}

MAX_LINES = 2000


class ProactiveWatch:
    def __init__(self, base_dir: Path | str,
                 *, log_name: str = "proactive_log.jsonl",
                 stats_name: str = "proactive_stats.json") -> None:
        self.base = Path(base_dir)
        self.log_path = self.base / log_name
        self.stats_path = self.base / stats_name
        self._stats: dict[str, Any] = {}
        self._load_stats()

    # ---------- 统计 ----------
    def _load_stats(self) -> None:
        try:
            if self.stats_path.exists():
                self._stats = json.loads(self.stats_path.read_text(encoding="utf-8"))
        except Exception:
            self._stats = {}

    @staticmethod
    def _today() -> str:
        if _timeutil is not None:
            try:
                return _timeutil.now().strftime("%Y-%m-%d")
            except Exception:
                pass
        return time.strftime("%Y-%m-%d")

    def _ensure_day(self) -> dict[str, Any]:
        today = self._today()
        if self._stats.get("date") != today:
            self._stats = {"date": today, "total": 0, "accepted": 0,
                           "by_source": {}, "by_reason": {}, "by_reason_code": {},
                           "by_stage": {}, "by_outcome": {},
                           "receipts": {"accepted": 0, "delivered": 0,
                                        "not_sent": 0, "unknown": 0}}
        return self._stats

    def _save_stats(self) -> None:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            tmp = self.stats_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._stats, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            tmp.replace(self.stats_path)
        except Exception:
            pass

    # ---------- 记录 ----------
    def candidate(self, source: str, kind: str, detail: str = "") -> dict[str, Any]:
        return {"source": str(source), "kind": str(kind), "detail": str(detail)[:120],
                "ts": time.time()}

    def record(self, cand: dict[str, Any], ok: bool, reason: str = "ok",
               extra: dict[str, Any] | None = None, *,
               stage: str | None = None, outcome: str | None = None,
               next_at: float | None = None,
               receipt: str | None = None,
               count: bool = True) -> None:
        stats = self._ensure_day()
        if count:
            stats["total"] = int(stats.get("total", 0)) + 1
            if ok:
                stats["accepted"] = int(stats.get("accepted", 0)) + 1
        source = str(cand.get("source") or "?")
        reason_code = str(reason or ("ok" if ok else "error"))
        stage = str(stage or ("delivery" if ok else _REASON_STAGE.get(reason_code, "delivery")))
        if outcome is None:
            outcome = "accepted" if ok else (
                "blocked" if reason_code in _BLOCK_REASONS else "skipped")
        receipt = receipt or ("accepted" if ok else "not_sent")
        by_source = stats.setdefault("by_source", {})
        if count:
            by_source[source] = int(by_source.get(source, 0)) + 1
        if count:
            if not ok:
                by_reason = stats.setdefault("by_reason", {})
                by_reason[reason_code] = int(by_reason.get(reason_code, 0)) + 1
            by_stage = stats.setdefault("by_stage", {})
            by_stage[stage] = int(by_stage.get(stage, 0)) + 1
            by_outcome = stats.setdefault("by_outcome", {})
            by_outcome[outcome] = int(by_outcome.get(outcome, 0)) + 1
            by_code = stats.setdefault("by_reason_code", {})
            by_code[reason_code] = int(by_code.get(reason_code, 0)) + 1
        receipts = stats.setdefault("receipts", {"accepted": 0, "delivered": 0,
                                                 "not_sent": 0, "unknown": 0})
        if receipt in receipts:
            receipts[receipt] = int(receipts.get(receipt, 0)) + 1
        self._save_stats()
        next_at_value = float(next_at or 0.0)
        entry: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": source,
            "kind": cand.get("kind"),
            "detail": cand.get("detail"),
            "ok": bool(ok),
            "reason": reason_code,
            "reason_code": reason_code,
            "reason_label": REASON_LABELS.get(reason_code, reason_code),
            "stage": stage,
            "outcome": outcome,
            "receipt": receipt,
            "next_at": (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(next_at_value))
                        if next_at_value > 0 else ""),
            "next_at_epoch": next_at_value,
        }
        if extra:
            entry["extra"] = extra
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._trim()
        except Exception:
            pass

    def reject(self, cand: dict[str, Any], reason: str,
               extra: dict[str, Any] | None = None, *,
               stage: str | None = None, next_at: float | None = None) -> None:
        self.record(cand, False, reason, extra, stage=stage, next_at=next_at)

    def accept(self, cand: dict[str, Any], extra: dict[str, Any] | None = None, *,
               stage: str = "delivery", receipt: str = "accepted",
               next_at: float | None = None) -> None:
        self.record(cand, True, "ok", extra, stage=stage, receipt=receipt,
                    next_at=next_at)

    def receipt(self, cand: dict[str, Any], receipt: str,
                extra: dict[str, Any] | None = None) -> None:
        """发送回执补记：accepted/delivered/not_sent/unknown。未知不重发。"""
        self.record(cand, receipt in ("accepted", "delivered"), "delivery", extra,
                    stage="delivery", outcome=("accepted" if receipt in
                                               ("accepted", "delivered") else "failed"),
                    receipt=receipt, count=False)

    def _trim(self) -> None:
        try:
            if not self.log_path.exists():
                return
            if self.log_path.stat().st_size < 300_000:
                return
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
            if len(lines) > MAX_LINES:
                self.log_path.write_text(
                    "\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")
        except Exception:
            pass

    # ---------- 查询 ----------
    def today_stats(self) -> dict[str, Any]:
        return dict(self._ensure_day())

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        try:
            if not self.log_path.exists():
                return []
            lines = self.log_path.read_text(encoding="utf-8").splitlines()[-limit:]
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except Exception:
                continue
        return out
