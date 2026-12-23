"""记忆目录语义检索（AMD 训好的 biencoder，2026-12-20，先影子）。

模型：bge-small-zh-v1.5 在 5718 条记忆上微调后的 biencoder，已导出 ONNX（int8 动态量化，
约 24MB）——只用 onnxruntime + tokenizers，不依赖 torch，适合 2 核小云机。
索引：memory_index.npz（emb (N,512) float32 + keys entry_id）。

目录（默认 <plugin_data>/semantic/）：
  memory_biencoder_onnx/model.int8.onnx + tokenizer.json
  memory_index.npz

所有函数不抛异常：加载/推理失败返回 None/[]，由调用方决定怎么记日志。
"""
from __future__ import annotations

import threading
from pathlib import Path

_LOCK = threading.Lock()
_CACHE: dict[str, tuple] = {}


def available(base) -> bool:
    """模型与索引是否就位（不触发加载）。"""
    try:
        base = Path(base)
        return (base / "memory_biencoder_onnx" / "model.int8.onnx").is_file() and \
            (base / "memory_biencoder_onnx" / "tokenizer.json").is_file() and \
            (base / "memory_index.npz").is_file()
    except Exception:
        return False


def _load(base):
    base = str(Path(base))
    with _LOCK:
        if base in _CACHE:
            return _CACHE[base]
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_dir = Path(base) / "memory_biencoder_onnx"
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        sess = ort.InferenceSession(str(model_dir / "model.int8.onnx"),
                                    sess_options=so,
                                    providers=["CPUExecutionProvider"])
        tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        tok.enable_truncation(max_length=128)
        pad_id = 0
        try:
            import json
            conf = json.loads((model_dir / "tokenizer_config.json").read_text(encoding="utf-8"))
            pad_id = int(conf.get("pad_token_id", 0) or 0)
        except Exception:
            pass
        tok.enable_padding(pad_id=pad_id, pad_token="[PAD]")
        z = np.load(str(Path(base) / "memory_index.npz"), allow_pickle=True)
        emb = np.asarray(z["emb"], dtype=np.float32)
        keys = [str(k) for k in z["keys"]]
        _CACHE[base] = (tok, sess, emb, keys)
        return _CACHE[base]


def _cosine(a, b):
    import numpy as np
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def top_keys(base, text, limit: int = 20) -> list[tuple[str, float]]:
    """给一句当前消息，返回最相似的 entry_id 与分数（余弦），按分数降序。"""
    try:
        tok, sess, emb, keys = _load(base)
        import numpy as np

        enc = tok.encode(str(text or ""))
        ids = np.asarray([enc.ids], dtype=np.int64)
        mask = np.asarray([enc.attention_mask], dtype=np.int64)
        out = sess.run(None, {"input_ids": ids, "attention_mask": mask})[0][0]
        q = np.asarray(out, dtype=np.float32)
        q = q / (np.linalg.norm(q) + 1e-9)
        if not keys or emb.shape[0] != len(keys):
            return []
        sims = emb @ q
        k = max(1, min(int(limit or 20), len(keys)))
        idx = np.argpartition(-sims, k - 1)[:k]
        idx = idx[np.argsort(-sims[idx])]
        return [(keys[int(i)], float(sims[int(i)])) for i in idx]
    except Exception:
        return []
