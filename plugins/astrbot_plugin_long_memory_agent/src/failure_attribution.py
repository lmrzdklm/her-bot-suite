# -*- coding: utf-8 -*-
"""失败归因与评估口径（2026-12-26 借 53 MemEvolve / 45 HarnessPro）。

- 记忆链路四环节：encode（写）/ store（存）/ retrieve（取）/ manage（管），
  失败时标一个环节，方便看问题集中在哪；
- 指标：成功率、平均成本、平均延迟；只按实测口径比，不靠感觉；
- 回归闸门：改动后验证集命中数不得下降，且至少不差于基线；
- 保留最多 3 档评估结果（回滚只看这 3 档）。
纯函数，不碰数据库。
"""
from __future__ import annotations

from typing import Any

STAGES = ("encode", "store", "retrieve", "manage")
_STAGE_WORDS = {
    "encode": ("写入", "抽取", "提炼", "记错", "漏记"),
    "store": ("存储", "落库", "覆盖", "丢了", "重复"),
    "retrieve": ("检索", "召回", "没搜到", "注入", "找不到"),
    "manage": ("归档", "清理", "权重", "剪枝", "审批"),
}


def normalize_stage(stage: Any, text: Any = "") -> str:
    raw = str(stage or "").strip().lower()
    if raw in STAGES:
        return raw
    joined = (raw + " " + str(text or ""))
    for name, words in _STAGE_WORDS.items():
        if any(word in joined for word in words):
            return name
    return "manage"


def classify_failure(stage: Any = "", text: Any = "") -> dict:
    name = normalize_stage(stage, text)
    return {"stage": name,
            "labels": list(_STAGE_WORDS.get(name, ())),
            "hint": {
                "encode": "写入环节：检查是不是把问句/不重要的内容记成了事实",
                "store": "存储环节：检查是不是被覆盖/重复/没有落库",
                "retrieve": "检索环节：检查关键词/语义/时间关系线是否漏召",
                "manage": "管理环节：检查归档、剪枝与审批是否误伤",
            }[name]}


def metrics(results: Any) -> dict:
    """results: 列表，每项 {ok: bool, cost: float?, latency_ms: float?}。"""
    rows = list(results or [])
    total = len(rows)
    if total == 0:
        return {"total": 0, "success_rate": 0.0, "avg_cost": 0.0, "avg_latency_ms": 0.0}
    ok = sum(1 for r in rows if bool((r or {}).get("ok")))
    costs = [float(r.get("cost") or 0.0) for r in rows if isinstance(r, dict)]
    lats = [float(r.get("latency_ms") or 0.0) for r in rows if isinstance(r, dict)]
    return {
        "total": total,
        "success": ok,
        "success_rate": round(ok / total, 4),
        "avg_cost": round(sum(costs) / len(costs), 4) if costs else 0.0,
        "avg_latency_ms": round(sum(lats) / len(lats), 1) if lats else 0.0,
    }


def passes_regression(before: Any, after: Any) -> bool:
    """验证集命中数不降才算通过；before/after 可为 int 或 {success: n}。"""
    def _n(v: Any) -> int:
        if isinstance(v, dict):
            return int(v.get("success") or v.get("hits") or 0)
        try:
            return int(v or 0)
        except Exception:
            return 0
    return _n(after) >= _n(before)


def keep_top(history: Any, max_keep: int = 3) -> list:
    """最多保留 max_keep 档评估结果（新的在前）。"""
    rows = list(history or [])
    return rows[-max(1, int(max_keep)):]


def pareto_best(results: Any) -> dict | None:
    """在成功率/成本/延迟三维里找不被支配的一档（精度优先，成本延迟作平价）。"""
    rows = [r for r in (results or []) if isinstance(r, dict)]
    if not rows:
        return None
    best = []
    for i, a in enumerate(rows):
        dominated = False
        for j, b in enumerate(rows):
            if i == j:
                continue
            if (b.get("success_rate", 0) >= a.get("success_rate", 0)
                    and b.get("avg_cost", 0) <= a.get("avg_cost", 0)
                    and b.get("avg_latency_ms", 0) <= a.get("avg_latency_ms", 0)
                    and (b.get("success_rate", 0) > a.get("success_rate", 0)
                         or b.get("avg_cost", 0) < a.get("avg_cost", 0)
                         or b.get("avg_latency_ms", 0) < a.get("avg_latency_ms", 0))):
                dominated = True
                break
        if not dominated:
            best.append(a)
    best.sort(key=lambda r: (-r.get("success_rate", 0), r.get("avg_cost", 0),
                             r.get("avg_latency_ms", 0)))
    return best[0] if best else None
