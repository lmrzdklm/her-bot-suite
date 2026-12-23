# -*- coding: utf-8 -*-
"""关联图（伴生图）——影子版（2026-12-14）。

借 DSH-DSHAI `packages/cognition/lib/memory/associations.js`（MIT）的设计：
同一轮里一起出现的记忆 id 记成一个 co-recall 事件，事件两两建边、边权按时间衰减。
当前只做**影子写入**：只记事件流，不参与召回、不改任何记忆。

边权公式（与它一致）：
    w ← clip( w·exp(−Δt/τ) + η·(1 − w), 0, 1 )
    τ = 30 天（指数时间常数，不是半衰期）；η: co-tag 0.30 / co-recall 0.15 / co-cite 0.30
读时规则（等接召回时再用）：w < 0.05 的边不展开；每点 top-8；总边 ≤ 2N。

纯函数 + 一个 append-only 事件文件；不读库、不调模型。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

TAU_DAYS = 30.0
MIN_EDGE_WEIGHT = 0.05
ETA = {"co-tag": 0.30, "co-recall": 0.15, "co-cite": 0.30}
MAX_EDGES_PER_NODE = 8
DAY = 86400.0
MAX_FILE_BYTES = 5 * 1024 * 1024


def clamp01(value: Any) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, n))


def update_edge(old_w: Any, days: float, kind: str = "co-recall") -> float:
    """按指数衰减 + 增量更新一条边的权重。days 可为负（当作 0）。"""
    w = clamp01(old_w)
    dt = max(0.0, float(days or 0.0))
    eta = ETA.get(str(kind or ""), ETA["co-recall"])
    decayed = w * (2.718281828459045 ** (-dt / TAU_DAYS))
    return clamp01(decayed + eta * (1.0 - decayed))


def event_pairs(ids: Sequence[str]) -> list[tuple[str, str]]:
    """一个事件内部的 id 两两配对（去自环、去重、保持稳定顺序）。"""
    uniq = [str(x) for x in dict.fromkeys(str(i) for i in (ids or ()) if str(i))]
    pairs: list[tuple[str, str]] = []
    for i in range(len(uniq)):
        for j in range(i + 1, len(uniq)):
            a, b = uniq[i], uniq[j]
            pairs.append((a, b) if a <= b else (b, a))
    return pairs


def prune_edges(edges: Mapping[str, Mapping[str, float]]) -> dict[str, dict[str, float]]:
    """读时规则：丢弃 w<0.05、每点保留权重最高的 top-8、双向对称。"""
    out: dict[str, dict[str, float]] = {}
    for node, nbrs in (edges or {}).items():
        keep = sorted(((str(k), clamp01(v)) for k, v in (nbrs or {}).items()),
                      key=lambda kv: kv[1], reverse=True)
        keep = [(k, v) for k, v in keep if v >= MIN_EDGE_WEIGHT][:MAX_EDGES_PER_NODE]
        if keep:
            out[str(node)] = dict(keep)
    return out


def record_event(path: str, ids: Sequence[str], *, kind: str = "co-recall",
                 now: float | None = None) -> bool:
    """把一个共现事件追加到 append-only 事件流。影子用：失败也不该影响主流程。"""
    pairs = event_pairs(ids)
    if not pairs:
        return False
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > MAX_FILE_BYTES:
            os.replace(path, path + ".1")
        row = {"t": int((now if now is not None else time.time()) * 1000), "kind": kind, "ids": [str(i) for i in dict.fromkeys(ids)]}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


def summarize(events: Iterable[Mapping[str, Any]], *, now: float | None = None) -> dict[str, dict[str, float]]:
    """从事件流累计边权（供以后接召回；现在只用于测试/统计）。"""
    cur = now if now is not None else time.time()
    edges: MutableMapping[str, MutableMapping[str, float]] = {}
    last: dict[tuple[str, str], float] = {}
    for ev in events or ():
        try:
            t = float(ev.get("t") or 0) / 1000.0
            kind = str(ev.get("kind") or "co-recall")
            ids = list(ev.get("ids") or ())
        except Exception:
            continue
        for a, b in event_pairs(ids):
            key = (a, b)
            prev = last.get(key)
            days = 0.0 if prev is None else max(0.0, (t - prev) / DAY)
            old = (edges.get(a) or {}).get(b, 0.0) if a != b else 0.0
            w = update_edge(old, days, kind)
            edges.setdefault(a, {})[b] = w
            edges.setdefault(b, {})[a] = w
            last[key] = t
    return prune_edges(edges)
