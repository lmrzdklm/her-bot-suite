# -*- coding: utf-8 -*-
"""记忆容量闸（借 SurfCore 记忆卡的 80/90/100% 容量告警 + 自动压缩）。

纯逻辑模块：不 import 插件外部依赖、不碰数据库、不抛异常。
调用方（main.py 心跳维护循环）负责数两个数：账本条数、摘要节点数，
本模块只做「算百分比 → 分档 → 给出允许的动作清单」。

保守原则：**只告警 + 只合并（roll_up，内容不丢）**，绝不删除/遗忘任何数据。
"""
from __future__ import annotations
from .common import clamp as _clamp, to_int as _to_int

# 分档名 → 日志尾部的「要做什么」（中文，只用于人和日志看）
_ACTION_TEXT = {
    "ok": "正常",
    "warn": "只告警",
    "compact": "合并旧摘要",
    "critical": "合并旧摘要+告警",
}

# 容量闸允许的真实动作只有这两种：roll_up=把未消费的旧摘要合并到上层（内容不丢），
# report=只打日志。**不允许 delete/forget**。
_ALLOWED_ACTIONS = ("roll_up", "report")






def _pct(count: int, cap: int) -> int:
    """count/cap 的百分比（四舍五入；cap 非法时按 1 算；封顶 999 防止日志爆长）。"""
    cap = max(1, _to_int(cap, 1))
    raw = int(round(_to_int(count, 0) * 100.0 / cap))
    return _clamp(raw, 0, 999)


def _level_of(pct: int, warn_pct: int, compact_pct: int) -> str:
    if pct >= 100:
        return "critical"
    if pct >= compact_pct:
        return "compact"
    if pct >= warn_pct:
        return "warn"
    return "ok"


def _note(catalog_count: int, summary_count: int, catalog_cap: int,
          summary_cap: int, catalog_pct: int, summary_pct: int,
          warn_pct: int) -> str:
    """一行说明「哪个维度最占地方」；两个维度都过警戒线时都列出来。"""
    catalog_desc = "账本 %d/%d=%d%%" % (catalog_count, catalog_cap, catalog_pct)
    summary_desc = "摘要 %d/%d=%d%%" % (summary_count, summary_cap, summary_pct)
    if summary_pct > catalog_pct:
        primary, secondary = summary_desc, catalog_desc
        secondary_pct = catalog_pct
    else:
        primary, secondary = catalog_desc, summary_desc
        secondary_pct = summary_pct
    if secondary_pct >= warn_pct:
        return "%s，%s" % (primary, secondary)
    return primary


def measure(catalog_count: int, summary_count: int, *,
            catalog_cap: int, summary_cap: int,
            warn_pct: int = 80, compact_pct: int = 90) -> dict:
    """算出容量档位与建议动作。

    参数：catalog_count=记忆账本条数，summary_count=摘要节点数；
    catalog_cap/summary_cap=各自容量上限；warn_pct/compact_pct=警戒/合并阈值（百分比）。

    返回：{level, catalog_pct, summary_pct, pct, action, note}
      - level: "ok" | "warn" | "compact" | "critical"
      - pct:   两个维度里较大的那个（分档只看它）
      - action: "none" | "report" | "roll_up"（调用方再按 next_action 展开）
    任何坏输入（负数 / 0 / 超大 / None / 字符串）都不抛异常，按保守值处理。
    """
    try:
        cat_cap = max(1, _to_int(catalog_cap, 1))
        sum_cap = max(1, _to_int(summary_cap, 1))
        cat_n = max(0, _to_int(catalog_count, 0))
        sum_n = max(0, _to_int(summary_count, 0))
        warn = _clamp(_to_int(warn_pct, 80), 0, 100)
        compact = _clamp(_to_int(compact_pct, 90), 0, 100)
        # 阈值写反（compact < warn）时按 warn 处理，保证分档单调、行为保守。
        if compact < warn:
            compact = warn
        cat_pct = _pct(cat_n, cat_cap)
        sum_pct = _pct(sum_n, sum_cap)
        pct = max(cat_pct, sum_pct)
        level = _level_of(pct, warn, compact)
        action = {"ok": "none", "warn": "report",
                  "compact": "roll_up", "critical": "roll_up"}[level]
        note = _note(cat_n, sum_n, cat_cap, sum_cap, cat_pct, sum_pct, warn)
        return {
            "level": level,
            "catalog_pct": cat_pct,
            "summary_pct": sum_pct,
            "pct": pct,
            "action": action,
            "note": note,
        }
    except Exception:  # 纯逻辑模块不抛异常：坏到算不出来就当作正常
        return {
            "level": "ok",
            "catalog_pct": 0,
            "summary_pct": 0,
            "pct": 0,
            "action": "none",
            "note": "容量读数异常，本轮跳过",
        }


def next_action(level: str, reasons=None) -> list:
    """按档位给出调用方该做的真实动作清单（只可能是 roll_up / report）。

    - ok:          []
    - warn:        ["report"]（只打日志）
    - compact:     ["roll_up", "report"]（合并旧摘要 + 打日志）
    - critical:    ["roll_up", "report"]
    - 未知档位:    ["report"]（保守：只告警，不动数据）
    reasons 是给调用方/日志的说明（例如 ["摘要积压"]），不改变动作集合。
    永远不返回 delete/forget/删除类动作。
    """
    try:
        lv = str(level or "").strip().lower()
    except Exception:
        lv = ""
    if lv in ("compact", "critical"):
        actions = ["roll_up", "report"]
    elif lv == "warn":
        actions = ["report"]
    elif lv == "ok":
        actions = []
    else:
        actions = ["report"]
    # 兜底：动作清单只保留白名单里的两种
    return [item for item in actions if item in _ALLOWED_ACTIONS]


def log_line(result) -> str:
    """把 measure 结果压成一行中文日志。

    例：长程记忆：记忆容量 78%（warn，摘要 1720/2000=86%）→ 只告警
    """
    try:
        data = result if isinstance(result, dict) else {}
        pct = _clamp(_to_int(data.get("pct"), 0), 0, 999)
        level = str(data.get("level") or "ok").strip().lower()
        if level not in _ACTION_TEXT:
            level = "ok"
        note = str(data.get("note") or "").strip()
        tail = _ACTION_TEXT[level]
        if note:
            return "长程记忆：记忆容量 %d%%（%s，%s）→ %s" % (pct, level, note, tail)
        return "长程记忆：记忆容量 %d%%（%s）→ %s" % (pct, level, tail)
    except Exception:
        return "长程记忆：记忆容量读数异常，本轮跳过"
