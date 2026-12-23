# -*- coding: utf-8 -*-
"""投递去重 + 话题重置（2026-12-19 借 ctxcompact index.js:268-310）。

三件套：
- repeatAfter：同一段（按候选文本指纹）在 N 轮内不再投递；
- topicReset：当轮 top-N 候选与上一轮 top-N 完全无交集，视为换话题，清空该会话去重表；
- 「N 轮后可重投」：超过 repeat_after 轮的旧记录不再拦。

纯逻辑、不碰文件、不抛异常；状态按会话（scope）分开，内存里一份。
默认参数下不改变旧调用方的返回值——只有显式调用 select() 才会过滤。
"""
from __future__ import annotations

DEFAULT_REPEAT_AFTER = 4
DEFAULT_TOP = 3


class DeliveryGate:
    """按会话维护「上一次投到第几轮」的去重表。"""

    def __init__(self, repeat_after: int = DEFAULT_REPEAT_AFTER,
                 top: int = DEFAULT_TOP) -> None:
        self.repeat_after = max(0, int(repeat_after))
        self.top = max(1, int(top))
        self._rounds: dict[str, int] = {}
        self._last_round: dict[str, dict[str, int]] = {}
        self._last_top: dict[str, set[str]] = {}

    def reset(self, scope: str | None = None) -> None:
        """清空一个会话或全部会话的去重状态。"""
        if scope is None:
            self._rounds.clear()
            self._last_round.clear()
            self._last_top.clear()
            return
        self._rounds.pop(scope, None)
        self._last_round.pop(scope, None)
        self._last_top.pop(scope, None)

    def select(self, scope: str, keys: list[str]) -> tuple[list[int], dict]:
        """筛出本轮可以投递的候选。

        参数 keys 是候选文本指纹（建议去空白后截断）。返回 (可投递下标列表, 信息)，
        信息含 reset / skipped / round。调用方拿到下标后再 mark() 记录。
        """
        scope = str(scope or "")
        key_list = [str(k or "") for k in keys]
        round_no = int(self._rounds.get(scope, 0)) + 1
        self._rounds[scope] = round_no

        top_now = {k for k in key_list[:self.top] if k}
        last_top = self._last_top.get(scope) or set()
        reset = False
        if top_now and last_top and not (top_now & last_top):
            # 换话题：上一轮的记录不该继续挡新话题的候选
            self._last_round.pop(scope, None)
            reset = True
        self._last_top[scope] = top_now

        seen = self._last_round.setdefault(scope, {})
        allowed: list[int] = []
        skipped = 0
        for index, key in enumerate(key_list):
            if not key:
                allowed.append(index)
                continue
            last = seen.get(key)
            if last is not None and round_no - last <= self.repeat_after:
                skipped += 1
                continue
            allowed.append(index)
        info = {"reset": reset, "skipped": skipped, "round": round_no}
        return allowed, info

    def mark(self, scope: str, keys: list[str]) -> None:
        """记下本轮真正投递出去的候选。"""
        scope = str(scope or "")
        round_no = int(self._rounds.get(scope, 0))
        seen = self._last_round.setdefault(scope, {})
        for key in keys:
            key = str(key or "")
            if key:
                seen[key] = round_no
        # 只保留还在窗口内的记录，防止长会话无限膨胀
        expired = [k for k, at in seen.items()
                   if round_no - int(at) > self.repeat_after]
        for key in expired:
            seen.pop(key, None)

    def state_size(self, scope: str | None = None) -> int:
        if scope is None:
            return sum(len(v) for v in self._last_round.values())
        return len(self._last_round.get(str(scope), {}))
