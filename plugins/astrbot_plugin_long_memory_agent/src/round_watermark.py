# -*- coding: utf-8 -*-
"""轮数水位（2026-12-13）。

借视频《活鱼感》：token 和轮数各设一条水位提醒，到点提醒自己主动交接窗口。
这是提醒，不是控制——不改上下文、不触发压缩，只在用户消息尾部加一行自用备注。
纯函数，不读库不写盘，计数交给调用方持有（重启即清零）。
"""
from __future__ import annotations

from typing import MutableMapping

ROUND_WATERMARK_TEXT = (
    "【水位提醒】这个窗口已经连续 %d 轮了，该考虑主动交接或新开一个窗口（自用，别照念）。"
)


def tick(counts: MutableMapping[str, int], key: str, threshold: int) -> tuple[int, str]:
    """给窗口 key 记一轮。返回 (当前轮数, 提醒文本或空串)。

    threshold <= 0 表示关闭（不计数、不提醒）；每满 threshold 轮提醒一次。
    """
    key = str(key or "default")
    if int(threshold or 0) <= 0:
        return int(counts.get(key, 0)), ""
    rounds = int(counts.get(key, 0)) + 1
    counts[key] = rounds
    if rounds % int(threshold) != 0:
        return rounds, ""
    return rounds, ROUND_WATERMARK_TEXT % rounds
