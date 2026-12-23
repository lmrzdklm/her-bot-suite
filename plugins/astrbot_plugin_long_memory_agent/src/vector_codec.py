# -*- coding: utf-8 -*-
"""向量存取：紧凑二进制 + 兼容旧 JSON 文本 + numpy 批量余弦 · 2026-12-01

背景：云端 memory.db 里 `embeddings.vector_json` 是 1024 维 JSON 文本，
每条约 22.6KB，14.7K 条占 342MB；每次语义检索都要 json.loads 一遍。
改成 float32 二进制（4KB/条）能省 ~280MB，检索用 numpy 批量算，快一个量级。

兼容：老行是 str 按 JSON 读，新行是 bytes 按二进制读，两种混存都能用，
所以迁移可以「边迁边跑」，不要求一次全转完。
"""
from __future__ import annotations

import array
import json
import math

try:
    import numpy as np
except Exception:  # pragma: no cover - 没 numpy 也能退回纯 Python
    np = None


def pack(values) -> bytes:
    """list[float] → float32 二进制（本机字节序；两端都是 x86，一致）。"""
    return array.array("f", (float(item) for item in values)).tobytes()


def unpack(value) -> list[float]:
    """bytes → list[float]；str → 老格式 JSON；其它按序列处理。"""
    if isinstance(value, (bytes, bytearray, memoryview)):
        arr = array.array("f")
        arr.frombytes(bytes(value))
        return arr.tolist()
    if isinstance(value, str):
        return [float(item) for item in json.loads(value)]
    return [float(item) for item in (value or [])]


def cosine_scores(qvec, vectors) -> list[float]:
    """qvec 与一批向量的余弦；维数对不上/坏数据一律给 nan（调用方用 s==s 过滤）。"""
    query = [float(x) for x in qvec]
    dim = len(query)
    rows = []
    for value in vectors:
        try:
            row = unpack(value)
        except Exception:
            rows.append(None)
            continue
        rows.append(row if len(row) == dim else None)
    if np is not None:
        out = [float("nan")] * len(vectors)
        valid = [(index, row) for index, row in enumerate(rows) if row]
        if valid:
            mat = np.asarray([row for _, row in valid], dtype=np.float32)
            vec = np.asarray(query, dtype=np.float32)
            denom = np.linalg.norm(mat, axis=1) * (float(np.linalg.norm(vec)) or 1.0)
            denom = np.where(denom == 0.0, 1.0, denom)
            scores = (mat @ vec) / denom
            for (index, _row), score in zip(valid, scores):
                out[index] = float(score)
        return out
    out = []
    qn = math.sqrt(sum(x * x for x in query)) or 1.0
    for row in rows:
        if row is None:
            out.append(float("nan"))
            continue
        dot = sum(a * b for a, b in zip(query, row))
        vn = math.sqrt(sum(x * x for x in row)) or 1.0
        out.append(dot / (qn * vn))
    return out


def is_packed(value) -> bool:
    """这条向量是不是已经是新的二进制格式（用于迁移进度核对）。"""
    return isinstance(value, (bytes, bytearray, memoryview))
