"""记忆目录精排（reranker ONNX int8，2026-12-21，先影子）。

模型：bge-reranker-base 微调版裁词表（250002→32107）+ 动态 int8 量化，约 111MB；
只依赖 onnxruntime + tokenizers。目录（默认 <plugin_data>/semantic/）：
  reranker_onnx/model.int8.onnx + tokenizer.json

所有函数不抛异常：缺模型/推理失败返回 None/[]，由调用方决定怎么记日志。
"""
from __future__ import annotations

import threading
from pathlib import Path

_LOCK = threading.Lock()
_CACHE: dict[str, tuple] = {}


def available(base) -> bool:
    """精排模型是否就位（不触发加载）。"""
    try:
        d = Path(base) / "reranker_onnx"
        return (d / "model.int8.onnx").is_file() and (d / "tokenizer.json").is_file()
    except Exception:
        return False


def _load(base):
    base = str(Path(base))
    with _LOCK:
        if base in _CACHE:
            return _CACHE[base]
        import onnxruntime as ort
        from tokenizers import Tokenizer

        d = Path(base) / "reranker_onnx"
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        sess = ort.InferenceSession(str(d / "model.int8.onnx"), sess_options=so,
                                    providers=["CPUExecutionProvider"])
        tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        tok.enable_truncation(max_length=256)
        tok.enable_padding(pad_id=1, pad_token="<pad>")
        _CACHE[base] = (tok, sess)
        return _CACHE[base]


def rank(base, query, texts, top_k: int = 10) -> list[float] | None:
    """给 query 和若干候选文本打分，返回与 texts 等长的分数（越高越相关）。"""
    try:
        tok, sess = _load(base)
        items = [str(t or "") for t in (texts or [])][:max(1, int(top_k or 10))]
        if not items:
            return []
        import numpy as np
        encs = [tok.encode(str(query or ""), t) for t in items]
        maxlen = max(len(e.ids) for e in encs)
        pad_id = 1
        ids, mask = [], []
        for e in encs:
            pad = maxlen - len(e.ids)
            ids.append(list(e.ids) + [pad_id] * pad)
            mask.append(list(e.attention_mask) + [0] * pad)
        out = sess.run(None, {
            "input_ids": np.asarray(ids, dtype=np.int64),
            "attention_mask": np.asarray(mask, dtype=np.int64),
        })[0]
        return [float(x) for x in np.asarray(out).reshape(-1)]
    except Exception:
        return None
