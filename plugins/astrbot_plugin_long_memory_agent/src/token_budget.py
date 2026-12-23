# -*- coding: utf-8 -*-
"""每日 token 额度闸（借 SurfCore token-budget.js 的分档思路，纯逻辑重写）。

来历：AstrBot 的 usage_stats 只记账不设闸，长对话/工具链容易一天烧穿。
本模块把 SurfCore 的「80% 提醒、100% 停」搬过来：调用方（main.py）负责取当日
prompt/completion token 数，本模块只做「算用量 → 分档 → 给动作」。

纯逻辑模块：不 import 插件内其它模块、不碰数据库、只用标准库 time、不抛异常。
额度未设（daily_token_cap <= 0）时只统计、不拦；所有坏输入一律容错。
"""
from __future__ import annotations
from .common import to_float as _to_float, to_int as _to_int

import time

# 默认提醒阈值（百分比）：到 80% 只提醒，不影响调用。
DEFAULT_WARN_PCT = 80

# 档位 → 日志尾部动作（中文，只给人看）
_TAIL = {"off": "未设上限（只统计）", "ok": "正常",
         "warn": "提醒", "stop": "停止调用"}



def _pct_text(pct) -> str:
    """百分比文字：整数去掉 .0（80），非整数保 1 位（80.1）。"""
    try:
        num = round(float(pct), 1)
    except (TypeError, ValueError):
        return "0"
    if num == int(num):
        return str(int(num))
    return "%.1f" % num

def human_tokens(n) -> str:
    """把 token 数变成人话：<1000 原样、<1e6 千分位、>=1e6 两位小数 M。

    例：934 → "934"；1200 → "1,200"；1200000 → "1.20M"。
    """
    count = max(0, _to_int(n, 0))
    if count < 1000:
        return str(count)
    if count < 1000000:
        return "{:,}".format(count)
    return "%.2fM" % (count / 1000000.0)

def measure(prompt_tokens, completion_tokens, *, daily_token_cap=0,
            warn_pct: int = DEFAULT_WARN_PCT) -> dict:
    """算当日 token 用量档位。

    参数：prompt_tokens/completion_tokens=当日累计（负数按 0）；
    daily_token_cap=每日上限（<=0 表示未设上限，只统计不改行为）；
    warn_pct=提醒阈值（规整到 1..99，默认 80）。

    返回：{level, used, pct, action, note}
      - level:  "off"（未设上限）| "ok" | "warn" | "stop"
      - used:   当日已用 token（prompt+completion）
      - pct:    用量占上限百分比（四舍五入 1 位；off 时为 0.0）
      - action: "allow" | "warn" | "stop"（调用方据此决定是否继续）
    任何坏输入（None/负数/字符串）都不抛异常：转不成 int 就当 0。
    """
    try:
        used = max(0, _to_int(prompt_tokens, 0)) + max(0, _to_int(completion_tokens, 0))
        cap = _to_int(daily_token_cap, 0)
        warn = max(1, min(99, _to_int(warn_pct, DEFAULT_WARN_PCT)))
        if cap <= 0:
            note = "今日已用 %s，未设每日上限" % human_tokens(used)
            return {"level": "off", "used": used, "pct": 0.0,
                    "action": "allow", "note": note}
        pct = round(used * 100.0 / cap, 1)
        if pct >= 100:
            level, action = "stop", "stop"
        elif pct >= warn:
            level, action = "warn", "warn"
        else:
            level, action = "ok", "allow"
        note = "今日已用 %s / %s（%s%%）" % (
            human_tokens(used), human_tokens(cap), _pct_text(pct))
        return {"level": level, "used": used, "pct": pct,
                "action": action, "note": note}
    except Exception:  # 纯逻辑模块不抛异常：坏到算不出来就放行
        return {"level": "off", "used": 0, "pct": 0.0,
                "action": "allow", "note": "token 读数异常，本轮跳过"}

def estimate_cost(prompt_tokens, completion_tokens, *,
                  price_prompt_per_m=0.0,
                  price_completion_per_m=0.0) -> float:
    """按「每百万 token 单价（元）」估算本次花费，四舍五入到 4 位小数。

    例：prompt 1.2M × ¥2/M + completion 0.3M × ¥8/M = 4.8 元。
    """
    prompt = max(0, _to_int(prompt_tokens, 0))
    completion = max(0, _to_int(completion_tokens, 0))
    pp = max(0.0, _to_float(price_prompt_per_m, 0.0))
    pc = max(0.0, _to_float(price_completion_per_m, 0.0))
    return round((prompt * pp + completion * pc) / 1000000.0, 4)

def log_line(result, *, cost=None) -> str:
    """把 measure 结果压成一行中文日志（cost 给出时追加「约 ¥x.xx」）。

    例：长程记忆：token 额度 82%（今日已用 1.20M / 1.50M）→ 提醒
    """
    try:
        data = result if isinstance(result, dict) else {}
        level = str(data.get("level") or "ok").strip().lower()
        if level not in _TAIL:
            level = "ok"
        tail = _TAIL[level]
        note = str(data.get("note") or "").strip()
        if level == "off":
            used = max(0, _to_int(data.get("used"), 0))
            line = "长程记忆：token 额度未设上限（今日已用 %s）→ %s" % (
                human_tokens(used), tail)
        else:
            pct = _pct_text(_to_float(data.get("pct"), 0.0))
            # note 形如「今日已用 X / Y（80.1%）」，日志里百分比放外面，去掉尾部括号
            body = note.rsplit("（", 1)[0].strip(" ，")
            if body:
                line = "长程记忆：token 额度 %s%%（%s）→ %s" % (pct, body, tail)
            else:
                line = "长程记忆：token 额度 %s%% → %s" % (pct, tail)
        if cost is not None:
            line += "，约 ¥%.2f" % _to_float(cost, 0.0)
        return line
    except Exception:
        return "长程记忆：token 额度读数异常，本轮跳过"

def day_key(now=None) -> str:
    """当日 key（UTC，YYYY-MM-DD），与 storage.add_usage() 的记账日一致。

    now 给 epoch 秒就按它算，不给用当前时间。
    """
    try:
        stamp = time.time() if now is None else _to_float(now, 0.0)
        return time.strftime("%Y-%m-%d", time.gmtime(stamp))
    except (TypeError, ValueError, OverflowError, OSError):
        return time.strftime("%Y-%m-%d", time.gmtime())
