# -*- coding: utf-8 -*-
"""反馈驱动的上下文压缩水位（借 dsh-stream-agent 第 1 条，纯逻辑重写）。

来历（12-13 评估 dsh-stream-agent，笔记 notes/dsh-stream-agent-可借-20261213.md）：

- 压缩高水位不看固定阈值，而从每次响应上报的 usage 学；
- 供应商报上下文溢出就立刻压一次，并把水位**回退到溢出点之下**。

本模块只做纯计算，不碰文件、不碰数据库、不抛异常（坏输入一律容错）：

  observe()         一次成功调用后记下 prompt_tokens，更新峰值 / EWMA / 样本数
  note_overflow()   识别到上下文溢出时记下溢出点，把水位压到溢出点之下
  resolve()         由状态给出「水位 / 压力 / 档位」，调用方决定压不压、缩不缩
  detect_overflow() 从错误文本判断是不是上下文溢出（尽量抠出溢出点数）
  format_line()     压成一行中文日志

状态落盘和开关由调用方（main.py）负责：影子默认开（只打日志），
执行默认关（真的缩注入预算 / 溢出即压缩）。所有函数对 None / 坏值都返回
可用的值，绝不把主流程搞挂。
"""
from __future__ import annotations
from .common import to_float as _to_float, to_int as _to_int

import re
from datetime import datetime, timezone

# 还没学到任何东西时的保守起点：32K token 大约是 4.8 万字中文，够正常对话。
FLOOR_TOKENS = 32000
# 溢出后把水位定在溢出点的 75%（留 25% 余量给下一轮注入与出站内容）。
OVERFLOW_KEEP = 0.75
# 没见过溢出时，水位 = 近期 prompt 均值 × 1.2：稳态下压力约 83%，只有上下文
# **突然跳涨**（一次比近期均值涨 95% 以上）才报 tight/over，不会天天告警。
SAFE_GROWTH = 1.2
# EWMA 平滑系数：新样本占 20%，防单次异常值把水位带偏。
EWMA_ALPHA = 0.2
# 压力档位阈值：已知上限后看「实测 / 水位的绝对比例」，未知上限时看「跳变比例」。
TIGHT_AT = 0.8
UNKNOWN_TIGHT_AT = 0.95
UNKNOWN_OVER_AT = 1.15

# 上下文溢出的错误文本特征（小写匹配）。供应商说法五花八门，宁可宽一点：
# 误判的代价只是「这轮不重试 + 记一次水位回退」，比 5 次重试烧满屏 prompt 便宜。
_OVERFLOW_PATTERNS = (
    "context length", "context_length", "maximum context", "max context",
    "context window", "prompt is too long", "input is too long",
    "too many tokens", "maximum number of tokens", "reduce the length",
    "exceeds the maximum", "token limit exceeded", "上下文.*(超|过|溢出)",
    "超过.*(最大|上限|限制).*(长度|token|字符)", "输入.*太长",
)
# 从错误文本里抠 token 数的兜底：像 "maximum context length is 65536 tokens" /
# "requested 82000 tokens" 这类句子，取括号/句子里的最大数（通常就是溢出点）。
_TOKEN_NUM = re.compile(r"(\d{3,9})\s*(?:个)?\s*tokens?", re.IGNORECASE)
_ANY_NUM = re.compile(r"(\d{4,9})")






def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_state() -> dict:
    """空状态：调用方第一次加载时用。"""
    return {
        "samples": 0,
        "peak_tokens": 0,
        "ewma_tokens": 0.0,
        "last_tokens": 0,
        "known_limit_tokens": 0,
        "overflow_count": 0,
        "last_overflow_at": "",
        "last_update_at": "",
    }


def sanitize_state(raw) -> dict:
    """把落盘读回来的任意对象规整成合法状态（缺字段补默认、坏值归零）。"""
    state = new_state()
    if not isinstance(raw, dict):
        return state
    state["samples"] = max(0, _to_int(raw.get("samples"), 0))
    state["peak_tokens"] = max(0, _to_int(raw.get("peak_tokens"), 0))
    state["ewma_tokens"] = max(0.0, _to_float(raw.get("ewma_tokens"), 0.0))
    state["last_tokens"] = max(0, _to_int(raw.get("last_tokens"), 0))
    state["known_limit_tokens"] = max(
        0, _to_int(raw.get("known_limit_tokens"), 0))
    state["overflow_count"] = max(0, _to_int(raw.get("overflow_count"), 0))
    state["last_overflow_at"] = str(raw.get("last_overflow_at") or "")[:40]
    state["last_update_at"] = str(raw.get("last_update_at") or "")[:40]
    return state


def observe(state, prompt_tokens, *, now_iso: str = "") -> dict:
    """记一次成功调用的 prompt_tokens（反馈：模型真的吃下了这么多）。

    - 样本数 +1，峰值取历史最大，EWMA 平滑追踪近期水位，last 留最近一次；
    - prompt_tokens <= 0（provider 没上报）不算样本，原样返回；
    - 返回的是同一个 dict（内部已更新），坏状态就地重置。
    """
    if not isinstance(state, dict):
        return new_state()
    tokens = _to_int(prompt_tokens, 0)
    if tokens <= 0:
        return state
    samples = max(0, _to_int(state.get("samples"), 0))
    previous_ewma = _to_float(state.get("ewma_tokens"), 0.0)
    state["samples"] = samples + 1
    state["peak_tokens"] = max(_to_int(state.get("peak_tokens"), 0), tokens)
    if samples <= 0:
        state["ewma_tokens"] = float(tokens)
    else:
        state["ewma_tokens"] = round(
            EWMA_ALPHA * tokens + (1.0 - EWMA_ALPHA) * previous_ewma, 1)
    state["last_tokens"] = tokens
    state["last_update_at"] = now_iso or _now_iso()
    return state


def note_overflow(state, overflow_tokens=0, *, now_iso: str = "") -> dict:
    """记一次上下文溢出，把水位回退到溢出点之下。

    overflow_tokens 能拿到就用它当溢出点；拿不到就用「最近一次成功 prompt × 1.25」
    估一个（至少比上次大，宁可保守）；都没有就只记次数，不动已知上限。
    """
    if not isinstance(state, dict):
        return new_state()
    state["overflow_count"] = max(0, _to_int(state.get("overflow_count"), 0)) + 1
    state["last_overflow_at"] = now_iso or _now_iso()
    limit = _to_int(overflow_tokens, 0)
    if limit <= 0:
        last = _to_int(state.get("last_tokens"), 0)
        peak = _to_int(state.get("peak_tokens"), 0)
        base = max(last, peak)
        if base > 0:
            limit = int(round(base * 1.25))
    if limit > 0:
        known = _to_int(state.get("known_limit_tokens"), 0)
        # 只降不升：同一家 provider 的最高已知上限取最小值，避免被一次偶发报错误导。
        state["known_limit_tokens"] = limit if known <= 0 else min(known, limit)
    return state


def watermark_tokens(state) -> int:
    """当前水位（token）。

    - 溢出过：已知上限 ×75%（这时水位是「安全线」）；
    - 没见过溢出：近期 prompt 均值 ×1.2（这时水位是「近期量级」的参照，
      用来发现上下文突然跳涨）；没有样本时用保守起点 32K。
    """
    if not isinstance(state, dict):
        return FLOOR_TOKENS
    known = _to_int(state.get("known_limit_tokens"), 0)
    if known > 0:
        return max(1024, int(round(known * OVERFLOW_KEEP)))
    samples = _to_int(state.get("samples"), 0)
    ewma = _to_float(state.get("ewma_tokens"), 0.0)
    if samples > 0 and ewma > 0:
        return max(FLOOR_TOKENS, int(round(ewma * SAFE_GROWTH)))
    return FLOOR_TOKENS


def resolve(state) -> dict:
    """算当前水位与压力档位（调用方据此打日志 / 决定要不要缩预算）。

    返回：{watermark, last_tokens, pressure, level, known_limit,
           overflow_count, budget_factor, learned}
      - level: "unknown"（还没样本）| "ok" | "tight"（≥80% 水位）| "over"（≥100%）
      - budget_factor: 执行态下注入预算的乘数（over 0.6 / tight 0.8 / ok 1.0）
    """
    state = sanitize_state(state)
    watermark = watermark_tokens(state)
    last = _to_int(state.get("last_tokens"), 0)
    pressure = round(float(last) / float(watermark), 3) if last > 0 else 0.0
    learned = (state["samples"] > 0 or state["overflow_count"] > 0)
    known = _to_int(state.get("known_limit_tokens"), 0)
    if not learned:
        level = "unknown"
    elif known > 0:
        # 已知上限：水位就是安全线，超过 100% 算 over，80% 起算 tight。
        if pressure >= 1.0:
            level = "over"
        elif pressure >= TIGHT_AT:
            level = "tight"
        else:
            level = "ok"
    else:
        # 未知上限：水位是近期均值×1.2，稳态压力≈83%；只有明显跳涨才算紧。
        if pressure >= UNKNOWN_OVER_AT:
            level = "over"
        elif pressure >= UNKNOWN_TIGHT_AT:
            level = "tight"
        else:
            level = "ok"
    if level == "over":
        factor = 0.6
    elif level == "tight":
        factor = 0.8
    else:
        factor = 1.0
    return {
        "watermark": int(watermark),
        "last_tokens": int(last),
        "pressure": float(pressure),
        "level": level,
        "known_limit": int(state.get("known_limit_tokens") or 0),
        "overflow_count": int(state.get("overflow_count") or 0),
        "budget_factor": factor,
        "learned": bool(learned),
    }


def detect_overflow(error_text) -> dict | None:
    """从错误文本判断是否上下文溢出；不是则返回 None。

    命中返回 {"hit": True, "tokens": <溢出点或 0>}。tokens 只是尽量估，
    估不到就是 0（note_overflow 会按峰值回退），不影响「命中」判断。
    """
    text = "" if error_text is None else str(error_text)
    if not text.strip():
        return None
    lowered = text.lower()
    if not any(re.search(pattern, lowered) for pattern in _OVERFLOW_PATTERNS):
        return None
    numbers = [int(x) for x in _TOKEN_NUM.findall(text)]
    if not numbers:
        numbers = [int(x) for x in _ANY_NUM.findall(text)]
    return {"hit": True, "tokens": max(numbers) if numbers else 0}


def human_tokens(n) -> str:
    """token 数变人话：<1000 原样，其余千分位（水位只看量级，不用 M 缩写）。"""
    count = max(0, _to_int(n, 0))
    return str(count) if count < 1000 else "{:,}".format(count)


def format_line(result, *, shadow: bool = True) -> str:
    """压成一行中文日志（影子态带「影子」二字，方便日志里区分）。"""
    try:
        data = result if isinstance(result, dict) else {}
        level = str(data.get("level") or "unknown")
        tag = "上下文水位影子" if shadow else "上下文水位"
        watermark = human_tokens(data.get("watermark"))
        last = human_tokens(data.get("last_tokens"))
        pct = int(round(_to_float(data.get("pressure"), 0.0) * 100))
        limit = _to_int(data.get("known_limit"), 0)
        overflow = _to_int(data.get("overflow_count"), 0)
        parts = ["%s：水位=%s token，实测=%s token（%d%%）→ %s" % (
            tag, watermark, last, pct, level)]
        if limit > 0:
            parts.append("已知上限=%s" % human_tokens(limit))
        if overflow > 0:
            parts.append("累计溢出=%d 次" % overflow)
        return "，".join(parts)
    except Exception:
        return "上下文水位：读数异常，本轮跳过"
