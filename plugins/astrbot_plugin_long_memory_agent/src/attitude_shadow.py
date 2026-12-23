# -*- coding: utf-8 -*-
"""好感/态度两维影子 · 2026-12-01（只观察，不动 user_affinity、不注入）

背景：`user_affinity` 只有一维 warmth，而且 `_affinity_nudge` 是确定性规则直接
±0.5/-1.5 写库——一两句话就能改，不像长期评价。这里把「两维 + 小步 EMA + 漂移 +
相关性折扣」整套机制跑在**影子文件**里：只累积、只打日志，一点不碰 memory.db、
不参与排序和提示词。攒够样本、主人看过方向再说上线。

影子状态：`<memory.db 同级的 attitude_shadow/state.json`，按 `scope|user` 分条。
"""
from __future__ import annotations

import json
import os
import tempfile
import time

from . import attitude

STATE_VERSION = 1


def _atomic_write_json(path: str, payload: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".attitude-shadow-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class AttitudeShadow:
    """两维影子的极简存储 + 单次互动推进。任何异常都只是跳过，不影响主链路。"""

    def __init__(self, base_dir: str, logger=None) -> None:
        self.dir = os.path.abspath(base_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "state.json")
        self.logger = logger
        self._data = self._load()

    # ── 存取 ──
    def _load(self) -> dict:
        try:
            data = json.load(open(self.path, encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except Exception:
            pass
        return {"v": STATE_VERSION, "users": {}}

    def _save(self) -> None:
        self._data["v"] = STATE_VERSION
        try:
            _atomic_write_json(self.path, self._data)
        except Exception as error:
            self._log("好感态度影子落盘失败（%s）" % str(error)[:80])

    def _log(self, text: str) -> None:
        if self.logger is not None:
            try:
                self.logger.info("长程记忆：%s", text)
            except Exception:
                pass

    # ── 查询 ──
    @staticmethod
    def _key(scope_id: object, user_id: object) -> str:
        return "%s|%s" % (str(scope_id or ""), str(user_id or ""))

    def snapshot(self, scope_id: object, user_id: object) -> dict:
        entry = (self._data.get("users") or {}).get(self._key(scope_id, user_id)) or {}
        return {
            "affection": float(entry.get("affection", attitude.DEFAULT)),
            "attitude": float(entry.get("attitude", attitude.DEFAULT)),
            "interactions": int(entry.get("interactions", 0)),
            "praises": int(entry.get("praises", 0)),
            "scolds": int(entry.get("scolds", 0)),
            "updated_at": float(entry.get("updated_at", 0) or 0),
        }

    # ── 推进 ──
    def update(self, scope_id: object, user_id: object, kind: str,
               relevance: str = "direct", now: float | None = None) -> dict:
        """一次互动 → 推进两维。返回给日志用的结果（不改任何线上排序/库）。"""
        now = float(now if now is not None else time.time())
        weight = attitude.relevance_weight(relevance)
        key = self._key(scope_id, user_id)
        if weight <= 0:
            # 跟她无关 / 没提她：不算一次联系，不动分数、不刷新 last_seen、不落盘
            entry = (self._data.get("users") or {}).get(key) or {}
            return {
                "scope_id": str(scope_id or ""), "user_id": str(user_id or ""),
                "kind": str(kind or ""), "relevance": str(relevance or ""),
                "weight": 0.0, "drift_steps": 0, "attribution": "",
                "before_affection": float(entry.get("affection", attitude.DEFAULT)),
                "after_affection": float(entry.get("affection", attitude.DEFAULT)),
                "before_attitude": float(entry.get("attitude", attitude.DEFAULT)),
                "after_attitude": float(entry.get("attitude", attitude.DEFAULT)),
                "interactions": int(entry.get("interactions", 0)),
                "praises": int(entry.get("praises", 0)),
                "scolds": int(entry.get("scolds", 0)),
                "changed": False,
            }
        users = self._data.setdefault("users", {})
        entry = users.get(key) or {
            "affection": attitude.DEFAULT,
            "attitude": attitude.DEFAULT,
            "interactions": 0,
            "praises": 0,
            "scolds": 0,
            "updated_at": now,
            "last_kind": "",
        }
        before_a = float(entry.get("affection", attitude.DEFAULT))
        before_t = float(entry.get("attitude", attitude.DEFAULT))
        last_seen = float(entry.get("updated_at") or now)
        days = max(0.0, (now - last_seen) / 86400.0)
        drift_steps = min(attitude.DRIFT_MAX_STEPS,
                          int(days // attitude.DRIFT_STEP_DAYS))
        after_a, after_t = before_a, before_t
        if drift_steps:
            after_a = attitude.drift(after_a, days)
            after_t = attitude.drift(after_t, days)
        attribution = ""
        changed = bool(drift_steps)
        normalized_kind = str(kind or "").strip().lower()
        if weight > 0 and normalized_kind in ("praise", "scold"):
            after_a, after_t, attribution = attitude.apply_interaction(
                after_a, after_t, normalized_kind, weight)
            entry["last_kind"] = normalized_kind
            if normalized_kind == "praise":
                entry["praises"] = int(entry.get("praises", 0)) + 1
            else:
                entry["scolds"] = int(entry.get("scolds", 0)) + 1
            changed = True
        elif weight > 0:
            entry["last_kind"] = normalized_kind or "neutral"
        entry["interactions"] = int(entry.get("interactions", 0)) + 1
        entry["affection"] = round(after_a, 1)
        entry["attitude"] = round(after_t, 1)
        entry["updated_at"] = now
        users[key] = entry
        if changed:
            self._save()
        return {
            "scope_id": str(scope_id or ""),
            "user_id": str(user_id or ""),
            "kind": normalized_kind,
            "relevance": str(relevance or ""),
            "weight": weight,
            "drift_steps": drift_steps,
            "attribution": attribution,
            "before_affection": before_a,
            "after_affection": entry["affection"],
            "before_attitude": before_t,
            "after_attitude": entry["attitude"],
            "interactions": entry["interactions"],
            "praises": int(entry.get("praises", 0)),
            "scolds": int(entry.get("scolds", 0)),
            "changed": changed,
        }

    def line(self, result: dict, *, user_id: object = "", scope_id: object = "") -> str:
        """结果 → 一行日志（影子口径：写明「未生效」）。"""
        if not isinstance(result, dict):
            return ""
        if not result.get("changed"):
            return ""
        return ("好感态度影子（未生效）user=%s scope=%s "
                "好感 %.1f→%.1f 态度 %.1f→%.1f 归因=%s 相关性=%s(%.1f) "
                "累计 %d 夸/%d 责 漂移 %d 步 [%s]") % (
            str(user_id or result.get("user_id") or "")[:20],
            str(scope_id or result.get("scope_id") or "")[:12],
            float(result.get("before_affection", 0)),
            float(result.get("after_affection", 0)),
            float(result.get("before_attitude", 0)),
            float(result.get("after_attitude", 0)),
            result.get("attribution") or "-",
            result.get("relevance") or "-",
            float(result.get("weight", 0)),
            int(result.get("praises", 0)),
            int(result.get("scolds", 0)),
            int(result.get("drift_steps", 0)),
            attitude.describe(float(result.get("after_affection", attitude.DEFAULT)),
                              float(result.get("after_attitude", attitude.DEFAULT))),
        )


__all__ = ["AttitudeShadow", "STATE_VERSION"]
