# -*- coding: utf-8 -*-
"""token 账本分项（借 qq-dsh-bridge 的 token-ledger.js / model-prices.js 思路）。

来历：插件只记 prompt/completion 两个总数，看不出「缓存到底省了多少」。
AstrBot 4.29.4 的 TokenUsage 已经区分 input_cached / input_other，DeepSeek、
OpenAI 的 usage 也带缓存命中字段，但各家字段名不一样。本模块把它们归一成
统一的五项账目，并给出命中率、成本估算和一行中文日志。

纯逻辑模块：只 import 标准库、不 import 插件内其它模块、不碰数据库，
所有坏输入（None / 字符串 / 缺字段 / 负数 / 乱嵌套）一律容错，不抛异常。
"""
from __future__ import annotations
from .common import to_float as _to_float

import time
from collections.abc import Mapping, Sequence
from typing import Any

# 归一化后的固定五项（其余字段一律丢弃）
_FIELDS = ("prompt", "completion", "cache_hit", "cache_miss", "cache_write")


def _to_int(value: Any, default: int = 0) -> int:
    """把任意输入安全转成非负 int（坏输入/负数都按 default=0）。"""
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return number if number > 0 else 0




def _is_mapping(value: Any) -> bool:
    """dict / aiosqlite.Row 之类；不依赖 collections.abc.Mapping 的实例判定。"""
    return isinstance(value, Mapping) or (
        not isinstance(value, (str, bytes, bytearray))
        and hasattr(value, "keys") and hasattr(value, "__getitem__"))


def _get(raw: Any, *names: str) -> Any:
    """按顺序取第一个存在的字段（mapping 键 / sqlite3.Row / 对象属性）；没有返回 None。

    2026-12-03 审计：sqlite3.Row 的 `name in row` 判的是**值**不是键，旧写法会让 Row
    静默全 0。这里先按键取（KeyError 再换下一个），不依赖 `in`。
    """
    if raw is None or isinstance(raw, (str, bytes, bytearray)):
        return None
    keys = getattr(raw, "keys", None)
    for name in names:
        try:
            if callable(keys) or _is_mapping(raw):
                try:
                    return raw[name]  # type: ignore[index]
                except (KeyError, IndexError, TypeError):
                    pass
            if hasattr(raw, name):
                return getattr(raw, name)
        except Exception:
            continue
    return None


def _first_int(raw: Any, *names: str) -> int:
    """取第一个能转成非负 int 的字段（None/坏值跳过）。"""
    for name in names:
        value = _get(raw, name)
        if value is None:
            continue
        return _to_int(value, 0)
    return 0


def _details(raw: Any) -> Any:
    """取 OpenAI 风格的 *_tokens_details 嵌套对象（可能是 dict 也可能是对象）。"""
    return _get(raw, "prompt_tokens_details", "input_tokens_details",
                "prompt_tokens_detail")


def _cached_from_details(raw: Any) -> int:
    """从 details 里取缓存命中 token 数。"""
    details = _details(raw)
    if details is None:
        return 0
    return _first_int(details, "cached_tokens", "cache_hit_tokens", "cached",
                      "cache_read_input_tokens")


def _cache_write_from_details(raw: Any) -> int:
    """从 details 或顶层取「写缓存」token 数（OpenAI 目前少见，兼容 Anthropic）。"""
    details = _details(raw)
    value = 0
    if details is not None:
        value = _first_int(details, "cache_write_tokens", "cache_creation_tokens",
                           "cache_creation_input_tokens")
    if value:
        return value
    return _first_int(raw, "cache_write_tokens", "cache_creation_input_tokens",
                      "prompt_cache_write_tokens")


def normalize_usage(raw: Any) -> dict[str, int]:
    """把各家 provider 的 usage 归一成五项非负整数账目。

    支持形态：
      a) AstrBot 4.29.4 的 ``TokenUsage``（属性 input_other / input_cached / output，
         也可能是 SimpleNamespace 或 dict）：prompt=input_other+input_cached；
      b) OpenAI 风格 dict：prompt_tokens / completion_tokens /
         prompt_tokens_details.cached_tokens（cached 是 prompt 的子集）；
      c) DeepSeek 风格 dict：prompt_cache_hit_tokens / prompt_cache_miss_tokens /
         completion_tokens；
      d) 外层带 ``usage`` 嵌套的响应体；None / 垃圾输入 → 全 0。

    不变量：``prompt == cache_hit + cache_miss``（非缓存部分算 miss），
    cache_write 单独记、不重复算进 prompt。永不抛异常。
    """
    result = {key: 0 for key in _FIELDS}
    try:
        if raw is None or isinstance(raw, (str, bytes, bytearray, bool)):
            return result
        if isinstance(raw, (int, float)):
            return result
        # 常见响应体：{"usage": {...}} 或对象里的 .usage
        nested = _get(raw, "usage")
        if nested is not None and (nested is not raw):
            nested_is_relevant = any(
                _get(nested, name) is not None
                for name in ("input_other", "input_cached", "output",
                             "prompt_tokens", "completion_tokens",
                             "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
                             "input", "output", "total"))
            if nested_is_relevant:
                raw = nested

        # a) AstrBot 4.29.4 TokenUsage：input_other / input_cached / output
        if (_get(raw, "input_other") is not None
                or _get(raw, "input_cached") is not None):
            cached = _first_int(raw, "input_cached")
            other = _first_int(raw, "input_other")
            result["cache_hit"] = cached
            result["cache_miss"] = other
            result["prompt"] = cached + other
            result["completion"] = _first_int(raw, "output")
            result["cache_write"] = _cache_write_from_details(raw) or _first_int(
                raw, "cache_write_tokens", "prompt_cache_write_tokens")
            return result

        # c) DeepSeek 风格：prompt_cache_hit_tokens / prompt_cache_miss_tokens
        if (_get(raw, "prompt_cache_hit_tokens") is not None
                or _get(raw, "prompt_cache_miss_tokens") is not None):
            cached = _first_int(raw, "prompt_cache_hit_tokens")
            miss = _first_int(raw, "prompt_cache_miss_tokens")
            result["cache_hit"] = cached
            result["cache_miss"] = miss
            result["prompt"] = cached + miss
            result["completion"] = _first_int(raw, "completion_tokens", "output")
            result["cache_write"] = _cache_write_from_details(raw) or _first_int(
                raw, "cache_write_tokens", "prompt_cache_write_tokens")
            return result

        # b) OpenAI 风格（也兼容 Anthropic 的 input_tokens/output_tokens）
        prompt = _first_int(raw, "prompt_tokens", "input_tokens", "input")
        completion = _first_int(raw, "completion_tokens", "output_tokens",
                                "output", "completion")
        cached = _cached_from_details(raw)
        if not cached:
            cached = _first_int(raw, "cached_tokens", "cache_hit_tokens",
                                "prompt_cache_hit_tokens",
                                "cache_read_input_tokens")
        cached = min(cached, prompt)
        result["prompt"] = prompt
        result["completion"] = completion
        result["cache_hit"] = cached
        result["cache_miss"] = prompt - cached
        result["cache_write"] = _cache_write_from_details(raw)
        return result
    except Exception:  # 纯逻辑模块不抛异常：坏到算不出来就当没记到
        return {key: 0 for key in _FIELDS}


def hit_rate(prompt_tokens: Any, cache_hit_tokens: Any) -> float:
    """缓存命中率（0~100，保留 1 位小数）；坏输入 / prompt<=0 → 0.0。"""
    try:
        prompt = _to_int(prompt_tokens)
        cached = _to_int(cache_hit_tokens)
        if prompt <= 0 or cached <= 0:
            return 0.0
        return round(min(100.0, cached * 100.0 / prompt), 1)
    except Exception:
        return 0.0


def _row_int(row: Any, *names: str) -> int:
    """从 usage_summary 行里取整数（兼容 prompt/prompt_tokens 两种键）。"""
    value = 0
    for name in names:
        got = _get(row, name)
        if got is not None:
            value = _to_int(got)
            break
    return value


def _empty_totals() -> dict[str, int]:
    return {"calls": 0, "prompt": 0, "completion": 0, "cache_hit": 0,
            "cache_miss": 0, "used": 0}


def _cost(totals: Mapping[str, Any], price_prompt: float, price_completion: float,
          cached_ratio: float) -> float:
    """按每百万 token 单价算成本；缓存命中部分按 cached_ratio 打折。"""
    prompt = _to_int(totals.get("prompt"))
    completion = _to_int(totals.get("completion"))
    cached = min(_to_int(totals.get("cache_hit")), prompt)
    discounted_prompt = (prompt - cached) + cached * cached_ratio
    return round((discounted_prompt * price_prompt
                  + completion * price_completion) / 1000000.0, 4)


def _day_row(row: Any) -> dict[str, Any]:
    """把 usage_summary 的一行（或坏行）转成内部统计行。"""
    item = {
        "day": str(_get(row, "day") or ""),
        "calls": _row_int(row, "calls"),
        "prompt": _row_int(row, "prompt", "prompt_tokens"),
        "completion": _row_int(row, "completion", "completion_tokens"),
        "cache_hit": _row_int(row, "cache_hit", "cache_hit_tokens"),
        "cache_miss": _row_int(row, "cache_miss", "cache_miss_tokens"),
        "cache_write": _row_int(row, "cache_write", "cache_write_tokens"),
    }
    item["used"] = item["prompt"] + item["completion"]
    return item


def _check_sequence(daily_rows: Any) -> list[Any]:
    """只接受可迭代的「行」序列；单个 dict / 字符串 → 空。"""
    if daily_rows is None or isinstance(daily_rows, (str, bytes, bytearray, Mapping)):
        return []
    if not isinstance(daily_rows, Sequence):
        return []
    return list(daily_rows)


def summarize(daily_rows: Any, *, price_prompt_per_m: float = 0.0,
              price_completion_per_m: float = 0.0,
              cached_price_ratio: float = 1.0,
              today_key: str | None = None) -> dict[str, Any]:
    """汇总 ``storage.usage_summary()['daily']``，给出总量、命中率、成本。

    参数 daily_rows：形如
      [{"day","calls","prompt_tokens","completion_tokens",
        "cache_hit_tokens","cache_miss_tokens"}]
    单价按「每百万 token 元」，缓存命中部分乘 ``cached_price_ratio``
    （0~1，默认 1.0=不打折）。返回：
      {"totals": {calls,prompt,completion,cache_hit,cache_miss,used},
       "hit_pct": float, "cost": float(4 位), "days": int,
       "today": {day,calls,prompt,completion,cache_hit,cache_miss,used,cost}}
    坏输入不抛异常：当没数据返回全 0。
    """
    try:
        price_prompt = max(0.0, _to_float(price_prompt_per_m))
        price_completion = max(0.0, _to_float(price_completion_per_m))
        ratio = min(1.0, max(0.0, _to_float(cached_price_ratio, 1.0)))
        rows = [_day_row(row) for row in _check_sequence(daily_rows)
                if isinstance(row, Mapping) or (
                    row is not None and hasattr(row, "keys"))]
        totals = _empty_totals()
        for row in rows:
            for key in ("calls", "prompt", "completion", "cache_hit",
                        "cache_miss"):
                totals[key] += row[key]
        totals["used"] = totals["prompt"] + totals["completion"]
        totals["cost"] = _cost(totals, price_prompt, price_completion, ratio)
        hit_pct = hit_rate(totals["prompt"], totals["cache_hit"])
        # 2026-12-03 审计：今日必须对真实 UTC 当天，不能把「最新有数据的一天」当今日
        key = str(today_key or "").strip()
        if not key:
            try:
                key = time.strftime("%Y-%m-%d", time.gmtime())
            except Exception:
                key = ""
        today = None
        if key:
            today = next((row for row in rows if row["day"] == key), None)
        if today is None:
            today = _day_row({"day": key})
        today = dict(today)
        today["cost"] = _cost(today, price_prompt, price_completion, ratio)
        return {"totals": totals, "hit_pct": hit_pct,
                "cost": totals["cost"], "days": len(rows), "today": today}
    except Exception:
        totals = _empty_totals()
        totals["cost"] = 0.0
        return {"totals": totals, "hit_pct": 0.0, "cost": 0.0, "days": 0,
                "today": {"day": "", **_empty_totals(), "cost": 0.0}}


def _pct_text(value: Any) -> str:
    """百分比文字：整数去掉 .0（68），非整数保 1 位（68.3）。"""
    try:
        number = round(float(value), 1)
    except (TypeError, ValueError, OverflowError):
        return "0"
    if number == int(number):
        return str(int(number))
    return "%.1f" % number


def _tokens_text(value: Any) -> str:
    """中文 token 数量：<1 万原样、<1 亿「x.x 万」、否则「x.xx 亿」。"""
    number = _to_int(value)
    if number < 10000:
        return str(number)
    if number < 100000000:
        return "%.1f 万" % (number / 10000.0)
    return "%.2f 亿" % (number / 100000000.0)


def log_line(summary: Any, *, label: str = "今日") -> str:
    """把 summarize 结果压成一行中文日志；任何坏输入都返回字符串。

    例：长程记忆：token 账本 今日 12.3 万（缓存命中 68%）≈ ¥0.42；
        近 7 天 81.5 万（缓存命中 71%）≈ ¥2.13
    """
    try:
        data = summary if isinstance(summary, Mapping) else {}
        totals = data.get("totals")
        if not isinstance(totals, Mapping):
            totals = {}
        today = data.get("today")
        if not isinstance(today, Mapping):
            today = totals
        used = _to_int(today.get("used"))
        calls = _to_int(today.get("calls"))
        if used <= 0 and calls <= 0 and _to_int(totals.get("used")) <= 0:
            return "长程记忆：token 账本 %s 暂无用量" % str(label or "今日")
        today_hit = hit_rate(today.get("prompt"), today.get("cache_hit"))
        today_cost = _to_float(today.get("cost"))
        days = _to_int(data.get("days"))
        total_used = _to_int(totals.get("used"))
        total_hit = data.get("hit_pct")
        if total_hit is None:
            total_hit = hit_rate(totals.get("prompt"), totals.get("cache_hit"))
        total_cost = _to_float(data.get("cost"))
        return ("长程记忆：token 账本 %s %s（缓存命中 %s%%）≈ ¥%.2f；"
                "近 %d 天 %s（缓存命中 %s%%）≈ ¥%.2f") % (
                    str(label or "今日"), _tokens_text(used), _pct_text(today_hit),
                    today_cost, days, _tokens_text(total_used),
                    _pct_text(total_hit), total_cost)
    except Exception:  # 纯逻辑模块不抛异常
        return "长程记忆：token 账本读数异常，本轮跳过"


def cache_reported(raw: Any) -> bool:
    """这份 usage 里到底有没有「缓存」字段（2026-12-09）。

    背景：DashScope 等 provider 的 usage 只有 prompt_tokens，没有缓存字段，
    旧日志会把这类调用记成 hit=0/miss=prompt → 0%，把整体命中率拉低成假象。
    这里只判断「有没有上报缓存」，不改 normalize_usage 的五项账目。
    """
    try:
        if raw is None or isinstance(raw, (str, bytes, bytearray, bool, int, float)):
            return False
        nested = _get(raw, "usage")
        if nested is not None and nested is not raw:
            if any(_get(nested, name) is not None
                   for name in ("input_other", "input_cached",
                                "prompt_tokens", "completion_tokens")):
                raw = nested
        # a) AstrBot TokenUsage / OpenAI details / DeepSeek 直给
        if (_get(raw, "input_cached") is not None
                or _get(raw, "input_other") is not None
                or _get(raw, "prompt_cache_hit_tokens") is not None
                or _get(raw, "prompt_cache_miss_tokens") is not None
                or _get(raw, "cached_tokens") is not None
                or _get(raw, "cache_hit_tokens") is not None
                or _get(raw, "cache_read_input_tokens") is not None):
            return True
        details = _details(raw)
        if details is not None and any(
                _get(details, name) is not None
                for name in ("cached_tokens", "cache_hit_tokens", "cached",
                             "cache_read_input_tokens")):
            return True
        return False
    except Exception:
        return False
