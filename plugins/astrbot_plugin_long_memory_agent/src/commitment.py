# -*- coding: utf-8 -*-
"""偏好 vs 承诺：写入侧的轻判定（2026-12-14，影子）。

借叶の尘「三插件更新」：模型回一句「我喜欢烤红薯」很容易被记成一条硬约；
他把日常偏好放进人设记忆、承诺放进 WILL 账本（不能随便改）。
我们这边已有 boundary_ledger 的 promises/refusals 分账 + prompts 要求类别词，
但**分类是模型自己写 subject 里的**，没有规则闸。这里补一个纯函数判定：

- promise  ：我答应 / 说好 / 约定 / 以后都 / 再也不 / 保证 / 必须 / 我会…（带承诺语气）
- preference：喜欢 / 爱喝 / 爱吃 / 讨厌 / 习惯 / 口味 / 忌口 …
- 两者都中：ambiguous（可能是「我以后再也不喝奶茶了」这种承诺化的偏好）
- 都不是：other

注意：影子期只打日志，不改 kind、不改状态、不进注入。等观察几天再决定是否自动改。
"""
from __future__ import annotations

import os
import re

ENABLED = os.environ.get("DSH_COMMITMENT_SHADOW", "1") != "0"

_PROMISE = re.compile(
    r"我答应|答应你|我保证|保证会|承诺|说好了|说好|约定|约好|以后都|以后再|再也不|从今以后|"
    r"下次一定|包在我身上|不反悔|我会(?:去|给|带|做|陪|帮|记得|准时)|我一定|必须|不能忘|记着"
)
_PREFERENCE = re.compile(
    r"喜欢|爱吃|爱喝|爱玩|爱看|爱听|爱去|讨厌|不喜欢|偏好|习惯|口味|爱吃|受不了|忌口|不吃|不喝|最爱"
)
_AMBIGUOUS = re.compile(r"以后|再也不|从今|答应|保证|约定")


def classify(subject: str = "", value: str = "") -> str:
    """返回 promise / preference / ambiguous / other。"""
    text = "%s %s" % (str(subject or ""), str(value or ""))
    # 承诺词优先：像「以后再也不喝奶茶了」既是偏好词又是承诺词，这是承诺不是喜好。
    if _PROMISE.search(text):
        return "promise"
    if _PREFERENCE.search(text):
        return "preference"
    return "other"


def advice_for(kind: str, subject: str = "", value: str = "") -> str:
    """给写入路径的影子建议。只返回一个标签，不产生副作用。

    - promise_like   ：挂在 preference 名下，但像承诺 → 该进承诺账、别当随口偏好
    - preference_like：挂在 rule/decision/fact 名下，但像偏好 → 该进人设偏好
    - ambiguous      ：两边都像，交给人/模型复核
    - ok             ：正常
    """
    verdict = classify(subject, value)
    k = str(kind or "").strip().lower()
    if k == "preference" and verdict == "promise":
        return "promise_like"
    if k in ("rule", "decision", "fact", "relationship") and verdict == "preference":
        return "preference_like"
    return "ok"
