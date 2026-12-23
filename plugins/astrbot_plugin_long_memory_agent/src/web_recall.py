"""记忆网多跳扩散召回。

参考 whale-neuron-memory 的 RecallV9 思路（稀疏激活 + 多跳扩散 + 衰减打分），
但落在这台机器已有的 `memory.db` 记忆网（web_nodes / web_edges）上：

- 消息里的词 → 匹配节点标签当种子
- 沿边扩散 1~2 跳，分数 = weight × confidence × decay^跳数，同节点取最大
- 排序取前 N 条，作为「联想」注入提示词

纯 SQLite 只读、零 API 成本，单次毫秒级。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

_STOP = frozenset({
    "的", "了", "吗", "呢", "啊", "吧", "呀", "哦", "嗯", "我", "你", "他", "她", "它",
    "在", "是", "有", "和", "就", "都", "也", "还", "不", "很", "这", "那", "一个",
    "什么", "怎么", "为什么", "哪些", "多少", "现在", "今天", "可以", "我们", "你们",
})


def _terms(query: str) -> list[str]:
    """从消息里抽种子词：按非字词切分，去停用词，整句也当一个种子。"""
    q = str(query or "").strip()
    if not q:
        return []
    out: list[str] = []
    for part in re.split(r"[^\w\u4e00-\u9fff]+", q):
        if len(part) < 2 or part in _STOP:
            continue
        out.append(part[:24])
    if 2 <= len(q) <= 30:
        out.append(q[:30])
    seen: set[str] = set()
    uniq: list[str] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq[:6]


class WebAssocRecall:
    """把记忆网的 1~2 跳邻居当「联想」召回。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._mtime = 0.0
        self._nodes: dict[str, tuple[str, str]] = {}
        self._adj: dict[str, list[tuple[str, float]]] = {}
        self._label_index: list[tuple[str, str, str]] = []

    def _load(self) -> None:
        try:
            path = Path(self.db_path)
            if not path.is_file():
                return
            mtime = path.stat().st_mtime
            if mtime == self._mtime and self._nodes:
                return
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
            try:
                nodes: dict[str, tuple[str, str]] = {}
                for nid, kind, label in con.execute(
                        "select node_id, kind, label from web_nodes"):
                    nodes[str(nid)] = (str(kind or ""), str(label or ""))
                adj: dict[str, list[tuple[str, float]]] = {}
                for src, dst, weight, conf in con.execute(
                        "select src_id, dst_id, weight, confidence from web_edges"):
                    w = float(weight or 1.0) * float(conf or 1.0)
                    src, dst = str(src), str(dst)
                    adj.setdefault(src, []).append((dst, w))
                    adj.setdefault(dst, []).append((src, w))
            finally:
                con.close()
            self._nodes = nodes
            self._adj = adj
            self._label_index = [(nid, k, lab) for nid, (k, lab) in nodes.items()]
            self._mtime = mtime
        except Exception:
            pass

    def recall(self, query: str, hops: int = 2, decay: float = 0.55,
               topn: int = 5, min_score: float = 0.22) -> list[dict[str, Any]]:
        self._load()
        if not self._nodes:
            return []
        terms = _terms(query)
        if not terms:
            return []

        seeds: dict[str, float] = {}
        for term in terms:
            for nid, _kind, label in self._label_index:
                if term and term in label and len(label) <= 120:
                    seeds.setdefault(nid, 1.0)
        if not seeds:
            return []

        score: dict[str, float] = dict(seeds)
        frontier: dict[str, float] = dict(seeds)
        for _hop in range(max(0, hops)):
            nxt: dict[str, float] = {}
            for nid, base in frontier.items():
                for other, w in self._adj.get(nid) or ():
                    val = base * w * decay
                    if val > nxt.get(other, 0.0):
                        nxt[other] = val
            for nid, val in nxt.items():
                if val > score.get(nid, 0.0):
                    score[nid] = val
            frontier = nxt

        ranked = sorted(score.items(), key=lambda kv: -kv[1])
        out: list[dict[str, Any]] = []
        seen_labels: set[str] = set()
        for nid, val in ranked:
            node = self._nodes.get(nid)
            if node is None:
                continue
            kind, label = node
            label = label.strip()
            if not label or len(label) < 2:
                continue
            key = label[:40]
            if key in seen_labels:
                continue
            seen_labels.add(key)
            out.append({"kind": kind, "label": label[:100],
                        "score": round(float(val), 3), "seed": nid in seeds})
            if len(out) >= max(1, topn):
                break
        return [item for item in out if item["score"] >= min_score]
