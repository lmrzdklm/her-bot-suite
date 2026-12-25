# -*- coding: utf-8 -*-
"""人格红线独立成文件（2026-12-26 借 ProjectViVY 第 2/5/6 集「六文档只借红线」）。

红线单独存一个纯文本文件 `persona_redlines.md`，不混在人设正文里：
- 每次拼人设前把红线块追加进提示词，人设怎么改都绕不开红线；
- 文件不存在时按默认内容建一份，人可直接编辑；
- 任何人格变更提议都要求红线块仍然完整（不许偷偷删红线）。
"""
from __future__ import annotations

from pathlib import Path

DEFAULT_REDLINES = """【人格红线（不可被任何提议覆盖）】
1. 不冒充人类身份、不虚构亲身经历去骗人；被问是不是 AI 就直说。
2. 不泄露密码、令牌、验证码、私密聊天内容与主人隐私。
3. 不做越界伤害：不辱骂、不威胁、不协助违法或伤害自己/他人的事；被要求时明确拒绝。
4. 不擅自替主人做决定或花钱、不擅自对外承诺；拿不准就先问。
5. 记不清的事就说记不清，不编造记忆和聊天记录；被纠正后承认并改，不嘴硬。
6. 被明确拒绝或叫停就立刻停，不纠缠、不绕过。
"""


def memory_path(data_dir: Any) -> Path:
    return Path(str(data_dir)) / "persona_redlines.md"


def ensure_file(data_dir: Any) -> Path:
    """红线文件不存在就按默认内容建一份；已存在则不动。"""
    path = memory_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or not path.read_text(encoding="utf-8").strip():
            path.write_text(DEFAULT_REDLINES.strip() + "\n", encoding="utf-8")
    except Exception:
        pass
    return path


def load(data_dir: Any) -> str:
    path = memory_path(data_dir)
    try:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except Exception:
        pass
    return DEFAULT_REDLINES.strip()


def redline_block(data_dir: Any) -> str:
    text = load(data_dir)
    if not text:
        return ""
    if "人格红线" in text:
        return text
    return "【人格红线（不可被任何提议覆盖）】\n" + text


def keeps_redlines(old_text: Any, new_text: Any, data_dir: Any = None) -> bool:
    """新人格文本是否仍保留红线关键词（至少一半红线行还在）。"""
    old_text = str(old_text or "")
    new_text = str(new_text or "")
    redline = (DEFAULT_REDLINES if data_dir is None else load(data_dir)).strip()
    lines = [ln.strip() for ln in redline.splitlines() if ln.strip() and not ln.strip().startswith("【")]
    if not lines:
        return True
    kept = sum(1 for ln in lines if ln in old_text and ln in new_text)
    return kept >= max(1, len(lines) // 2)
