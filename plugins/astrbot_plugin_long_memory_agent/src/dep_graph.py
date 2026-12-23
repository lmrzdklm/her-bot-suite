# -*- coding: utf-8 -*-
"""依据依赖图（2026-12-13）。

借视频《我把 DSH 的「眼睛」和「记忆」接起来了》：一条依据被纠正时，要顺着依赖关系
复查受影响的判断，并且拦住循环论证。这里只做纯图计算，不读库、不写盘、不调模型；
存取由 storage 负责。

依赖怎么定义：两条记忆共用同一批来源消息（evidence_json 里的 message id）即视为
「同一依据支撑的判断」。边**按时间定向：老的 → 新的**（依据在先、判断在后），
这样「下游」就是“基于这条依据做出的、比它新的判断”，正是纠正后要复查的那批。
（2026-12-13 实测：如果做成无向边，任意一条共用证据都会变成双向，而“双向”在图里
就是环——一晚上能报出 480 个假环。定向后环只在时间相同/倒挂时出现，才是真异常。）
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Sequence

MAX_NEIGHBORS = 20      # 单条最多连这么多邻居，防止同一段长对话把图连成一团
MIN_SHARED = 2          # 至少共用 2 条来源消息才算「同一依据」；1 条太松，会把整段对话连成团
MAX_DOWNSTREAM = 50


def evidence_ids(value: Any) -> set[str]:
    """把 evidence_json（list/JSON 字符串/None）解析成消息 id 集合。"""
    if not value:
        return set()
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return set()
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {str(x) for x in value if str(x)}


def _time_of(row: Any) -> str:
    for key in ("updated_at", "created_at", "last_confirmed_at"):
        try:
            value = str(row[key] or "")
        except Exception:
            value = ""
        if value:
            return value
    return ""


def build_edges(rows: Iterable[Any], *, min_shared: int = MIN_SHARED) -> dict[str, set[str]]:
    """rows：可索引出 entry_id / evidence_json（+ 时间列）的行或 dict。返回有向邻接表。

    min_shared：共用几条来源消息才算同源。默认 2——只共用 1 条时，同一段长对话派生
    的所有条目会互相连边，整图变成一个大团（实测 480 个 SCC），失去区分度。
    """
    by_message: dict[str, list[str]] = {}
    evidence: dict[str, set[str]] = {}
    times: dict[str, str] = {}
    nodes: list[str] = []
    for row in rows or ():
        try:
            eid = str(row["entry_id"])
        except Exception:
            continue
        if not eid:
            continue
        nodes.append(eid)
        try:
            ev = row["evidence_json"]
        except Exception:
            ev = ""
        ev_set = evidence_ids(ev)
        evidence[eid] = ev_set
        times[eid] = _time_of(row)
        for mid in ev_set:
            by_message.setdefault(mid, []).append(eid)
    edges: dict[str, set[str]] = {n: set() for n in nodes}
    need = max(1, int(min_shared))
    for ids in by_message.values():
        if len(ids) < 2:
            continue
        for a in ids:
            for b in ids:
                if a == b or b in edges[a] or len(edges[a]) >= MAX_NEIGHBORS:
                    continue
                if len(evidence.get(a, set()) & evidence.get(b, set())) < need:
                    continue
                ta, tb = times.get(a, ""), times.get(b, "")
                if ta and tb and ta < tb:      # 老的 → 新的：依据在前，判断在后
                    edges[a].add(b)
                elif ta and tb and ta > tb:
                    edges[b].add(a)
                # 时间相同/缺失：方向不可判，不连边（宁可漏，不乱报）
    return edges


def downstream(edges: Mapping[str, Iterable[str]], roots: Iterable[str],
               max_depth: int = 2, limit: int = MAX_DOWNSTREAM) -> list[str]:
    """从 roots 出发，广度优先找受影响的判断（不含 roots 自身）。"""
    seen = {str(r) for r in roots}
    frontier = list(seen)
    out: list[str] = []
    for _ in range(max(0, int(max_depth))):
        nxt: list[str] = []
        for node in frontier:
            for nb in edges.get(node, ()) or ():
                nb = str(nb)
                if nb in seen:
                    continue
                seen.add(nb)
                out.append(nb)
                nxt.append(nb)
                if len(out) >= limit:
                    return out
        frontier = nxt
        if not frontier:
            break
    return out


def find_cycles(edges: Mapping[str, Iterable[str]]) -> list[list[str]]:
    """Tarjan 强连通分量（迭代版）。返回大小 >1 的分量（互相依赖=循环论证）。"""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0

    for start in list(edges):
        if start in index:
            continue
        work: list[tuple[str, int]] = [(start, 0)]
        while work:
            node, child_i = work.pop()
            if child_i == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            neighbors = list(edges.get(node, ()) or [])
            recursed = False
            for i in range(child_i, len(neighbors)):
                nb = str(neighbors[i])
                if nb not in index:
                    work.append((node, i + 1))
                    work.append((nb, 0))
                    recursed = True
                    break
                if nb in on_stack:
                    low[node] = min(low[node], index[nb])
            if recursed:
                continue
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                if len(comp) > 1 or (comp and comp[0] in (edges.get(comp[0], ()) or ())):
                    result.append(comp)
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return result
