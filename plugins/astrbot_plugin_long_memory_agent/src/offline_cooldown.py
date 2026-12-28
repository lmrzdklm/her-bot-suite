# -*- coding: utf-8 -*-
"""断网/网络错误冷却（2026-12-28 借栖忆 dsh-qiyi index.js 的离线跳过）。

背景：插件内的蒸馏/风格学习/人物档案/反思等后台调用，断网时每一轮都会
重新撞一次网络（有的还要重试 5 次），白烧日志与时间。这里只做一件事：
把「看起来是网络/连接问题」的错误认出来，记住一个冷却截止时间；
冷却期内后台调用直接跳过，等网络恢复（冷却到期）再补。

边界：
- 只认连接类错误（DNS/拒绝连接/断开/代理/SSL/连接超时），**不认**
  「模型返回空」「内容审核」「上下文溢出」「provider 不存在」等业务错误；
- 不推进任何业务水位——本模块不碰存储，调用方跳过时不写任何结果；
- 纯函数 + 一个进程内的小状态对象，方便单测。
"""
from __future__ import annotations

from typing import Any

# 30~600 秒之间，默认 180 秒；太短挡不住连环重试，太长恢复后迟迟不补。
DEFAULT_COOLDOWN_SECONDS = 180.0

# 错误文本里的连接类特征（小写匹配）。只收明确的网络故障词，
# 避免把「模型超时」（慢模型）误判成断网。
_OFFLINE_MARKERS: tuple[str, ...] = (
    "connection refused",
    "connection reset",
    "connection aborted",
    "connection closed",
    "connectionerror",
    "connecterror",
    "clientconnectorerror",
    "serverdisconnectederror",
    "network is unreachable",
    "network unreachable",
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname",
    "getaddrinfo failed",
    "failed to resolve",
    "no route to host",
    "max retries exceeded",
    "proxyerror",
    "failed to establish a new connection",
    "connecttimeout",
    "connect timeout",
    "connect timed out",
    "ssl:",
    "certificate verify failed",
    "unexpected eof",
    "remote end closed connection",
)


def looks_offline(error: Any) -> bool:
    """错误是否像「断网/连不上」：看异常类型名与错误文本。"""
    if error is None:
        return False
    try:
        name = type(error).__name__.lower()
    except Exception:  # noqa: BLE001
        name = ""
    if name in {
        "connectionerror", "connecterror", "clientconnectorerror",
        "serverdisconnectederror", "proxyerror", "newconnectionerror",
        "connecttimeout",
    }:
        return True
    text = str(error).lower()
    return any(marker in text for marker in _OFFLINE_MARKERS)


class OfflineCooldown:
    """进程内冷却窗口：失败时记截止时间，窗口内调用方直接跳过。"""

    def __init__(self, seconds: float = DEFAULT_COOLDOWN_SECONDS,
                 clock: Any = None) -> None:
        self.seconds = max(1.0, float(seconds or DEFAULT_COOLDOWN_SECONDS))
        self._clock = clock
        self.until = 0.0

    def _now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        import time
        return time.time()

    def active(self) -> float:
        """还在冷却就返回剩余秒数（0 表示可以调用）。"""
        remaining = self.until - self._now()
        return remaining if remaining > 0 else 0.0

    def note_failure(self, error: Any = None) -> float:
        """网络错误时开冷却；返回冷却到什么时候（epoch 秒）。非网络错误不触发。"""
        if error is not None and not looks_offline(error):
            return 0.0
        self.until = self._now() + self.seconds
        return self.until

    def note_success(self) -> None:
        """成功调用一次就提前解冻：网络明显恢复了，不用等满。"""
        self.until = 0.0
