# -*- coding: utf-8 -*-
"""停机断层自述（影子用，2026-12-18）。

借《最完整，最朴实，最适合大众的记忆系统》里「死亡断层 / 跨越断层·续接时间线」：
重启/开机后先知道「上次在线到现在中间空了多久」，醒来不假装一直在线。

- 进程活着时按固定间隔写心跳文件；插件启动时读上次心跳，算出断层间隔；
- 先只打一行影子日志并记下自述文本，**不改任何注入**（回滚：DSH_DOWNTIME_SHADOW=0）；
- 状态文件放插件数据目录（memory.db 旁边），两端各一份，不碰 memory.db。

纯函数 + 一个小状态文件；任何异常都不向上抛。
"""
from __future__ import annotations

import json
import os
import tempfile
import time

_OFF_VALUES = {"0", "off", "false", "no"}

MIN_GAP_SECONDS = 300        # 小于 5 分钟当普通重启，不当断层
HEARTBEAT_SECONDS = 300      # 活着时每 5 分钟记一次心跳


def shadow_enabled() -> bool:
    """DSH_DOWNTIME_SHADOW 默认开；设 0/off/false/no 关。"""
    try:
        raw = os.environ.get("DSH_DOWNTIME_SHADOW", "1")
        return str(raw).strip().lower() not in _OFF_VALUES
    except Exception:
        return False


def on_enabled() -> bool:
    """正式生效开关（2026-12-22）：DSH_DOWNTIME_MODE=on 才把断层自述注入上下文。"""
    try:
        raw = os.environ.get("DSH_DOWNTIME_MODE", "log")
        return str(raw).strip().lower() in ("1", "on", "true", "yes")
    except Exception:
        return False


def format_gap(seconds) -> str:
    """把秒数说成人话：不到 1 分钟 / N 分钟 / N 小时 M 分钟 / N 天 M 小时。"""
    try:
        total = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return "不到 1 分钟"
    minutes = total // 60
    if minutes < 60:
        return "%d 分钟" % minutes
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        return "%d 小时%s" % (hours, (" %d 分钟" % rem_min) if rem_min else "")
    days, rem_hours = divmod(hours, 24)
    return "%d 天%s" % (days, (" %d 小时" % rem_hours) if rem_hours else "")


def shadow_line(gap_seconds) -> str:
    """如果将来要注入，大概长这样（现在只进日志）。"""
    return ("[断层] 上次在线到现在中间空了 %s。不用假装一直在线，也不必主动提起；"
            "对方问起就照实说。" % format_gap(gap_seconds))


class DowntimeTracker:
    """读写一份小心跳文件，回答「这次启动前断了多久」。"""

    def __init__(self, directory) -> None:
        self.dir = str(directory or "")
        self.path = os.path.join(self.dir, "downtime.json")
        self.last_seen = 0.0
        self.gap_seconds = 0.0
        self.gap_at = 0.0
        self.gap_text = ""
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.last_seen = float(data.get("at") or 0.0)
            self.gap_seconds = float(data.get("last_gap_seconds") or 0.0)
            self.gap_at = float(data.get("last_gap_at") or 0.0)
            self.gap_text = str(data.get("last_gap_text") or "")
        except Exception:
            self.last_seen = 0.0

    def _save(self, now) -> None:
        try:
            os.makedirs(self.dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".downtime-", suffix=".tmp", dir=self.dir)
            try:
                payload = {"at": float(now), "iso": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(now)))}
                if self.gap_seconds > 0 and self.gap_at > 0:
                    payload["last_gap_seconds"] = float(self.gap_seconds)
                    payload["last_gap_at"] = float(self.gap_at)
                    payload["last_gap_text"] = self.gap_text or shadow_line(self.gap_seconds)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except Exception:
            pass

    def heartbeat(self, now=None) -> None:
        """进程还活着：刷新上次在线时间。"""
        try:
            stamp = float(now if now is not None else time.time())
            self.last_seen = stamp
            self._save(stamp)
        except Exception:
            pass

    def startup(self, now=None) -> dict | None:
        """启动时调一次：返回断层信息（没有上次心跳返回 None），并写入新心跳。"""
        try:
            stamp = float(now if now is not None else time.time())
            prior = float(self.last_seen or 0.0)
            self.last_seen = stamp
            if prior <= 0:
                self.gap_seconds = 0.0
                self.gap_at = 0.0
                self.gap_text = ""
                self._save(stamp)
                return None
            gap = max(0.0, stamp - prior)
            self.gap_seconds = gap
            self.gap_at = stamp
            self.gap_text = shadow_line(gap)
            self._save(stamp)
            return {
                "gap_seconds": gap,
                "gap_text": format_gap(gap),
                "line": shadow_line(gap),
                "reached": gap >= MIN_GAP_SECONDS,
            }
        except Exception:
            return None


def recent_note(directory, *, max_age_hours: float = 6.0, now=None) -> str:
    """读上次启动留下的断层自述；超过 max_age_hours 或未达阈值返回空串。"""
    try:
        if not on_enabled():
            return ""
        stamp = float(now if now is not None else time.time())
        with open(os.path.join(str(directory or ""), "downtime.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
        gap_at = float(data.get("last_gap_at") or 0.0)
        gap = float(data.get("last_gap_seconds") or 0.0)
        if gap_at <= 0 or gap < MIN_GAP_SECONDS:
            return ""
        if stamp < gap_at or stamp - gap_at > max(0.1, float(max_age_hours)) * 3600.0:
            return ""
        return str(data.get("last_gap_text") or "") or shadow_line(gap)
    except Exception:
        return ""
