# -*- coding: utf-8 -*-
"""按上下文占用率开关记忆注水（2026-12-19 借 whalelife 思路）。

上下文水位（compact_watermark）已经能从每次响应的 usage 算出压力档位：
ok / tight / over。本模块只做裁决：压力紧（tight/over）时，把整包注入切到
小注入（lean），省下的大段记忆让模型用工具现查。

模式（配置 context_usage_lean_mode）：
- off  ：不看占用率，完全沿用原配置；
- log  ：影子（默认）——只打日志说「现在会切/不会切」，不改行为；
- on   ：压力 tight/over 时自动切 lean。

纯函数：坏输入一律当 unknown，不抛异常。
"""
from __future__ import annotations

MODES = ("off", "log", "on")


def normalize_mode(mode) -> str:
    raw = str(mode or "log").strip().lower()
    return raw if raw in MODES else "log"


def decide(level, *, base_lean: bool = False, mode: str = "log") -> dict:
    """由水位档位裁决是否切小注入。

    返回 {lean, shadow, tight, level, mode}：
    - lean：是否真的用小注入（base_lean 已经开小注入时保持开）；
    - shadow：是否需要打一条影子日志（压力紧、原本没开小注入、模式不是 off）。
    """
    mode = normalize_mode(mode)
    lvl = str(level or "unknown").strip().lower()
    tight = lvl in ("tight", "over")
    base = bool(base_lean)
    active = base or (mode == "on" and tight)
    shadow = (mode in ("log", "on")) and tight and not base
    return {
        "lean": bool(active),
        "shadow": bool(shadow),
        "tight": bool(tight),
        "level": lvl,
        "mode": mode,
    }


def shadow_line(decision, *, pressure: float = 0.0) -> str:
    """压成一行中文影子日志。"""
    data = decision if isinstance(decision, dict) else {}
    pct = int(round(max(0.0, float(pressure or 0.0)) * 100))
    return ("长程记忆：占用率注水 shadow 压力=%d%% 档位=%s → 会切小注入=%s（未生效）"
            % (pct, str(data.get("level") or "unknown"),
               "是" if data.get("tight") else "否"))
