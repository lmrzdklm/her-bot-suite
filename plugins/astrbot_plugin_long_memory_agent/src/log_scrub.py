# -*- coding: utf-8 -*-
"""日志脱敏（2026-12-19 借 ctxcompact lib/hide.js + 我们已有的凭据脱敏）。

作用：把本机绝对路径、profile 名、凭据扫成占位符，避免日志/诊断/issue 外发时
裸奔。只处理字符串，不改业务数据；坏输入原样返回。

- `/root/x/y`、`/home/ubuntu/x`、`/tmp/x`、`/opt/x`、`/sdcard/x` → `<path>`
- `profiles/web` → `profiles/<profile>`
- 凭据复用 `memory_guard.scrub_secrets`（没有就跳过，不影响主功能）
"""
from __future__ import annotations

import re

_PATH_RE = re.compile(
    r"(?<![\w/])(?:/root|/home/[^/\s\"'<>]+|/tmp|/opt|/sdcard|/Users/[^/\s\"'<>]+)"
    r"(?:/[^\s\"'<>，。；：、）)\]]*)?")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s\"'<>]+")
_PROFILE_RE = re.compile(r"(?i)\bprofiles?/([A-Za-z0-9._\-]+)")


def scrub_paths(text: str) -> str:
    """路径 / profile 名打码。"""
    out = _PROFILE_RE.sub("profiles/<profile>", str(text or ""))
    out = _WIN_PATH_RE.sub("<path>", out)
    out = _PATH_RE.sub("<path>", out)
    return out


def scrub_log_text(text) -> str:
    """日志文本脱敏：凭据优先，再处理路径。"""
    raw = "" if text is None else str(text)
    if not raw:
        return raw
    out = raw
    try:
        from .memory_guard import scrub_secrets
        out, _hits = scrub_secrets(out)
    except Exception:
        pass
    try:
        out = scrub_paths(out)
    except Exception:
        pass
    return out


class ScrubFilter:
    """logging.Filter：记录进入 handler 前把 msg 里的路径/凭据打码。"""

    def filter(self, record) -> bool:  # noqa: D401
        try:
            raw = record.getMessage()
            cleaned = scrub_log_text(raw)
            if cleaned != raw:
                record.msg = cleaned
                record.args = ()
        except Exception:
            pass
        return True


def install(logger_obj) -> bool:
    """给插件 logger 装脱敏过滤器（幂等）。失败返回 False，不影响启动。"""
    try:
        filters = list(getattr(logger_obj, "filters", []) or [])
        if any(isinstance(item, ScrubFilter)
               for item in filters):
            return True
        logger_obj.addFilter(ScrubFilter())
        return True
    except Exception:
        return False
