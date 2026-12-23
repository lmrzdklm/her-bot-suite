# -*- coding: utf-8 -*-
"""投递验真 + 空醒过滤（2026-12-20，借 dsh-wanwan 1.2 的两条机制）。

投递验真
--------
一次自主/定时动作（任务队列 kind=agent、AstrBot 定时任务）跑完后，不说一句话
就算做完：

- 只读工具（get_/list_/read_/search_/find_/browser_ 等）不算「动手」；
- 工具结果里带失败词的也不算；
- 只有至少一个非只读工具成功执行，才算 verdict="did"。

判定记到 data/wake_verdicts.jsonl（滚动 500 行），任务 kind=agent 的返回串也会
带上「验真：…」。只观察/标注，不改任务成败，也不自动重跑。

空醒过滤
--------
群例行巡查（_proactive_round）在调模型之前先看有没有新材料：

- 自上次巡查后，scope_seq 有没有涨（新消息/新事件都会涨）；
- 没涨 → 这轮不醒：直接跳过、不花 token（proactive 日志记 empty_wake）。

巡查真的跑完一轮（模型返回，不管有没有发言）后记下标记；调用失败不记，
下次还会醒来补看。标记存 data/wake_patrol_marks.json。

两个开关都由 PluginConfig 读取：
    wake_verify_enabled         默认 False（关）
    empty_wake_filter_enabled   默认 False（关）
小满可按需在插件配置里打开；任一处异常都吞掉，只打日志，不影响主流程。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

try:  # 市场规范：日志器取自 astrbot.api；单测/独立导入时退化为标准库
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger(__name__)

# ── 只读工具白名单（只「看」，不算动手）────────────────────────────
# 前缀是兜底；没列到的工具一律按「动手」算——宁可高估，也不把真做了误判成没做。
READONLY_PREFIXES = ("get_", "list_", "read_", "search_", "find_", "browser_")

READONLY_EXACT = frozenset({
    "ask_user",
    "browse",
    "explain_jargon",
    "identify_user",
    "look_at_image",
    "recent_events",
    "screenshot_messages",
    # 记忆/日记/成果箱/程序等只读入口
    "memory_catalog",
    "memory_graveyard",
    "memory_trace",
    "diary_days",
    "diary_history",
    "diary_list",
    "her_home_look",
    "her_home_recall",
    "her_home_self",
    "opening_list",
    "owner_logs",
    "person_profile",
    "program_list",
    "program_read",
    "program_screenshot",
    "program_view",
    "script_list",
    "task_list",
    "design_list",
    "design_load",
    "extension_list",
    "extension_manual",
    "astrbot_market_search",
    "astrbot_runtime_inventory",
    "astrbot_skill_list",
    "napcat_catalog",
    "kb_list",
    "kb_search",
    "media_recent",
    "media_fetch_url",
    # QQ/QQ 空间只读
    "group_admin",
    "group_config",
    "group_files",
    "group_memory",
    "group_topics",
    "qq_download_profile",
    "qq_friend_list",
    "qq_group_list",
    "qq_group_members",
    "qq_my_profile",
    "qq_recent_history",
    "qq_stranger_info",
    "qzone_friend_feeds",
    "qzone_friend_posts",
    "qzone_list",
    "qzone_msg_detail",
    # 网络读取
    "web_fetch",
    "web_search",
})

# 结果里出现这些词，说明这次工具调用没做成（和 main._DELIVERY_BAD_WORDS 同源，收紧一点）
FAIL_WORDS = (
    "已跳过", "已阻止", "已取消", "已撤销", "拒绝", "静默时段",
    "失败", "错误", "异常", "找不到", "未能", "无法", "没取到",
    "不是QQ号", "一条消息都没", "没有可用", "不可用", "未就绪",
    "未启用", "刚发过", "不重复",
)

MAX_VERDICTS = 500
_VERDICT_TEXT = {
    "did": "动手了",
    "failed": "动了但没成",
    "only_read": "只看了看，没动手",
    "no_action": "没动手",
}


def is_readonly(tool: Any) -> bool:
    """工具名是不是只读。空名当只读（不拿它凑「动手」）。"""
    name = str(tool or "").strip().lower()
    if not name:
        return True
    return name in READONLY_EXACT or name.startswith(READONLY_PREFIXES)


def _failed(outcome: Any) -> bool:
    text = str(outcome or "").strip()
    if not text:
        return False
    return any(word in text for word in FAIL_WORDS)


def judge_results(results: Any) -> dict[str, Any]:
    """把 action loop 的 results 判成 did / failed / only_read / no_action。"""
    rows: list[tuple[str, Any]] = []
    if isinstance(results, (list, tuple)):
        for item in results:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or "").strip()
            if not tool:
                continue
            rows.append((tool, item.get("result")))
    did: list[str] = []
    failed: list[str] = []
    readonly: list[str] = []
    for tool, outcome in rows:
        if is_readonly(tool):
            readonly.append(tool)
        elif _failed(outcome):
            failed.append(tool)
        else:
            did.append(tool)
    if did:
        verdict = "did"
    elif failed:
        verdict = "failed"
    elif readonly:
        verdict = "only_read"
    else:
        verdict = "no_action"
    text = _VERDICT_TEXT[verdict]
    if did:
        text += "（" + "、".join(did[:5]) + "）"
    elif failed:
        text += "（" + "、".join(failed[:5]) + "）"
    return {
        "verdict": verdict,
        "text": text,
        "did": did[:20],
        "failed": failed[:20],
        "readonly": readonly[:20],
        "readonly_count": len(readonly),
        "total": len(rows),
    }


class WakeGate:
    """状态器：投递验真账本 + 群巡查的最后 seq。"""

    def __init__(
        self,
        base_dir: str | Path,
        *,
        verify_enabled: bool = False,
        empty_wake_enabled: bool = False,
    ) -> None:
        self.base = Path(base_dir)
        self.verify_enabled = bool(verify_enabled)
        self.empty_wake_enabled = bool(empty_wake_enabled)
        self.marks_path = self.base / "wake_patrol_marks.json"
        self.verdicts_path = self.base / "wake_verdicts.jsonl"

    # ---------- 空醒过滤 ----------
    def _read_marks(self) -> dict[str, Any]:
        try:
            data = json.loads(self.marks_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_marks(self, marks: dict[str, Any]) -> None:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            tmp = self.marks_path.with_name(self.marks_path.name + ".tmp")
            tmp.write_text(json.dumps(marks, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.marks_path)
        except Exception as error:
            try:
                logger.info("长程记忆：空醒标记写入失败（%s）", str(error)[:120])
            except Exception:
                pass

    def should_skip_patrol(self, scope: str, latest_seq: Any) -> bool:
        """自上次巡查后没有新的 scope_seq → 这轮空醒，返回 True。"""
        if not self.empty_wake_enabled:
            return False
        try:
            seq = int(latest_seq)
        except (TypeError, ValueError):
            return False
        if seq <= 0:
            return False
        prev = self._read_marks().get(str(scope))
        try:
            return seq <= int(prev)
        except (TypeError, ValueError):
            return False

    def note_patrol(self, scope: str, latest_seq: Any) -> None:
        """巡查真的跑完一轮后，记下当时看到的 seq。"""
        if not self.empty_wake_enabled:
            return
        try:
            seq = int(latest_seq)
        except (TypeError, ValueError):
            return
        if seq <= 0:
            return
        marks = self._read_marks()
        marks[str(scope)] = seq
        # 只留最近 200 个 scope，防白名单变化后无限涨
        if len(marks) > 200:
            keep = sorted(marks.items(), key=lambda kv: str(kv[0]))[-200:]
            marks = dict(keep)
        self._write_marks(marks)

    # ---------- 投递验真 ----------
    def verify(self, result: Any) -> dict[str, Any]:
        results = result.get("results") if isinstance(result, dict) else result
        return judge_results(results)

    def record_verdict(self, *, scope: str, task: str, verdict: dict[str, Any],
                       now: float | None = None) -> None:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            row = {
                "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.localtime(now if now is not None else time.time())),
                "scope": str(scope or "")[:80],
                "task": str(task or "")[:120],
                "verdict": str(verdict.get("verdict") or ""),
                "text": str(verdict.get("text") or "")[:200],
                "did": list(verdict.get("did") or [])[:10],
                "failed": list(verdict.get("failed") or [])[:10],
                "readonly_count": int(verdict.get("readonly_count") or 0),
                "total": int(verdict.get("total") or 0),
            }
            with self.verdicts_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            # 防无限涨：每次写后数一下行数，超上限就截断最旧的
            try:
                lines = self.verdicts_path.read_text(encoding="utf-8").splitlines()
                if len(lines) > MAX_VERDICTS:
                    keep = lines[-MAX_VERDICTS:]
                    tmp = self.verdicts_path.with_name(self.verdicts_path.name + ".tmp")
                    tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
                    os.replace(tmp, self.verdicts_path)
            except Exception:
                pass
        except Exception as error:
            try:
                logger.info("长程记忆：投递验真记账失败（%s）", str(error)[:120])
            except Exception:
                pass
