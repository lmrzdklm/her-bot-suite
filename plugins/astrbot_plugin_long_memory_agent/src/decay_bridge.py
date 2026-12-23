# -*- coding: utf-8 -*-
"""三层淡忘的统一口径（2026-12-01 定稿，只读桥接，不改任何一层的行为）。

## 现状：三套曲线各自独立
1. 语义记忆 `decay.py`：memory.db 的条目按 kind 给半衰期（topic 3 天、fact/关系 60 天…），
   `strength = imp**0.8 * exp(-k*真实小时/imp) + recall 加成`。
2. 身体痕迹 `sleep_decay.py`：`R = exp(-Δ有效时间/S)`，睡着的时间不计入衰减钟，
   深睡涨 S、间隔效应涨 S、REM 削情绪。
3. 家的回忆 `her_home.py`：`score *= 0.5**(age/21天)`，被想起过再加权。

三条曲线都往「永不忘」推，会互相抵消：语义层给 recall 加成、身体层给深睡巩固、
家层给 hit 加权——如果再把某一层的加成写进另一层，条目就永远掉不下去。

## 口径（谁算谁的，跨层只准看不准写）
A. 时间基准：语义层、家层用**真实时钟**；只有身体层用「有效时钟」（扣睡眠）。
   睡觉不等于记忆被巩固到 memory.db，别跨层暂停别人的衰减。
B. 稳定度加成封闭：recall/reinforce 只进语义层；深睡巩固/间隔效应只进身体层；
   「被想起加权」只进家层。禁止把 A 层的加成写进 B 层。
C. 不混算排序：注入时各层分小节、各自排序，不做统一分数榜。
D. 唯一允许的交叉是**语境提示**（刚醒/睡前/很累时，同一分数档内优先挑对应记忆），
   必须带开关、先影子观察，且只调顺序不改分数。
E. 统一温度尺：三层各自的 0~1 强度映射到同一把 0~100 温度尺，**只用于日志/审阅/人看**；
   禁止从温度反推任何一层的参数（温度不是分数，不参与排序）。

这个模块只有纯函数，不 import memory.db、不读不写状态；接不接线都不影响线上行为。
"""
from __future__ import annotations

import math

try:  # 包内 / 单测两种导入方式都支持
    from . import decay as _decay
except ImportError:  # pragma: no cover
    import decay as _decay  # type: ignore

# 三层的名字（日志/审阅统一用这三个词）
LAYER_SEMANTIC = "semantic"   # memory.db 语义记忆
LAYER_BODY = "body"           # 身体痕迹
LAYER_HOME = "home"           # 家的回忆

HOME_RECALL_HALF_LIFE_DAYS = 21.0   # 与 her_home.py 的 RECALL_HALF_LIFE_DAYS 对齐
HOME_HIT_BONUS_PER_HIT = 0.1        # 与 her_home.recall 的 1.0 + 0.1*min(5,hits) 对齐
HOME_HIT_BONUS_CAP = 5

# 温度尺分档（只用于人看）
TEMP_BUCKETS = (
    (75.0, "鲜活"),
    (50.0, "温热"),
    (25.0, "变淡"),
    (10.0, "快忘了"),
    (0.0, "想不起来"),
)


def _clamp(value, low=0.0, high=1.0):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    if value != value:  # NaN
        return low
    return low if value < low else high if value > high else value


def layer_of(kind: str) -> str:
    """按条目类型判断它属于哪一层（只认已知名字，未知默认语义层）。"""
    name = str(kind or "").strip().lower()
    if name in {"touch", "stroke", "hug", "cut", "bruise", "cramp", "menses",
                "climax", "intimate", "eat", "drink", "sleep", "wake", "exert",
                "rest", "scratch", "toilet", "pee", "release", "pad", "wipe",
                "swallow", "hear", "see"}:
        return LAYER_BODY
    if name in {"note", "work", "event", "home_event", "recall"}:
        return LAYER_HOME
    return LAYER_SEMANTIC


def effective_hours(real_hours: float, asleep_hours: float = 0.0) -> float:
    """身体层的「有效小时」：睡着的不进衰减钟（口径 A，只给身体层用）。"""
    return max(0.0, float(real_hours or 0.0) - max(0.0, float(asleep_hours or 0.0)))


def semantic_half_life_days(kind: str) -> float:
    """语义层半衰期（天），直接取 decay.py 的表，不再另立一套。"""
    key = str(kind or "").strip().lower()
    return float(_decay.HALFLIFE_DAYS.get(key, _decay.DEFAULT_HALFLIFE_DAYS))


def semantic_strength(importance, last_touch, recalls=0, reinforce=0, now=None, kind=""):
    """语义层强度：就是 decay.strength，只是统一入口，提醒别在外面另算。"""
    return _decay.strength(importance, last_touch, recalls, reinforce, now=now, kind=kind)


def body_recency(delta_seconds, stability_seconds) -> float:
    """身体层「还多清楚」：R = exp(-Δ/S)，Δ 必须是有效时间（扣完睡眠）。"""
    delta = max(0.0, float(delta_seconds or 0.0))
    s = max(1.0, float(stability_seconds or 1.0))
    return math.exp(-delta / s)


def home_recall_score(age_days, hits: int = 0) -> float:
    """家层回忆分：21 天半衰 + 被想起加权，封顶 1（口径 B：加成只留在家层）。"""
    age = max(0.0, float(age_days or 0.0))
    score = 0.5 ** (age / HOME_RECALL_HALF_LIFE_DAYS)
    bonus = 1.0 + HOME_HIT_BONUS_PER_HIT * min(HOME_HIT_BONUS_CAP, max(0, int(hits or 0)))
    return _clamp(score * bonus)


def temperature(value) -> float:
    """把任意一层 0~1 的强度放到同一把 0~100 温度尺上（口径 E，只给人看）。"""
    return round(100.0 * (_clamp(value) ** 0.7), 1)


def describe(value) -> str:
    """温度 → 人话档位词。"""
    temp = temperature(value)
    for floor, word in TEMP_BUCKETS:
        if temp >= floor:
            return word
    return TEMP_BUCKETS[-1][1]


def layer_temperatures(strength=None, recency=None, home_score=None) -> dict:
    """一次把三层温度摆出来（日志/审阅用）。没给的层不出现，绝不拿别层的值顶。"""
    out = {}
    if strength is not None:
        out[LAYER_SEMANTIC] = {"value": _clamp(strength), "temp": temperature(strength),
                               "word": describe(strength)}
    if recency is not None:
        out[LAYER_BODY] = {"value": _clamp(recency), "temp": temperature(recency),
                           "word": describe(recency)}
    if home_score is not None:
        out[LAYER_HOME] = {"value": _clamp(home_score), "temp": temperature(home_score),
                           "word": describe(home_score)}
    return out


def context_hint(*, asleep: bool = False, sleep_debt_hours: float = 0.0,
                 hour: int | None = None) -> dict:
    """口径 D 的语境提示（只调顺序不改分数，默认不接线）。

    返回 {"hint": 人话, "tie_break": "prefer_before_sleep"/"prefer_recent"/"",
          "reason": 为什么}。调用方负责决定要不要用、要不要先影子观察。
    """
    hint = ""
    tie_break = ""
    reason = ""
    try:
        debt = float(sleep_debt_hours or 0.0)
    except (TypeError, ValueError):
        debt = 0.0
    if asleep:
        hint, tie_break, reason = "睡着", "prefer_before_sleep", "睡眠中，接她睡前的语境"
    elif debt >= 6.0:
        hint, tie_break, reason = "缺觉", "prefer_recent", "睡眠债高，优先最近发生的事"
    elif debt >= 3.0:
        hint, tie_break, reason = "有点累", "prefer_recent", "睡眠债偏高，别翻太旧的事"
    elif hour is not None and (int(hour) >= 22 or int(hour) < 6):
        hint, tie_break, reason = "深夜", "prefer_recent", "深夜说话，优先近处的事"
    return {"hint": hint, "tie_break": tie_break, "reason": reason}


def rules() -> tuple[str, ...]:
    """口径条文（写进日志/笔记时直接引用，防止各处说法漂移）。"""
    return (
        "A 时间基准：语义/家用真实时钟，只有身体层用有效时钟（扣睡眠）",
        "B 加成封闭：recall 只进语义层、深睡/间隔只进身体层、hit 只进家层，禁止跨层写",
        "C 排序分小节：各层各自排序，不做统一分数榜",
        "D 唯一交叉是语境提示：只调顺序、带开关、先影子观察",
        "E 温度尺只给人看：不参与排序、禁止反推参数",
    )
