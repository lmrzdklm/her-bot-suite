# -*- coding: utf-8 -*-
"""人格变更提议（2026-12-26 借 48 SkillHone 的决策历史 + 36 WikiSkill 的依据层）。

规则：
- bot 只能"提议"，不能直接改人设；提议落到审阅闸门（review_gate），
  主人 `/longmem review ok <id>` 批准后才写回 prompt_injections。
- 被拒的提议也保留（review_pending.jsonl + review_gate.log），里面有
  旧文本、新文本、理由、依据；下次想提可以查当初为什么被拒。
- 生效后旧文本留在 evidence.old_content / old_effective 里，可回滚。
- 这里只放纯函数（校验/差异/预览），不碰数据库，方便离线测试。
"""
from __future__ import annotations

import difflib
from typing import Any

MIN_LEN = 40
MAX_LEN = 4000


def normalize(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


def validate_proposal(old: Any, new: Any) -> tuple[str, str]:
    """校验新人格；返回 (旧文本, 新文本)。不合规抛 ValueError。"""
    old_text = normalize(old)
    new_text = normalize(new)
    if not new_text:
        raise ValueError("新人格内容为空")
    if len(new_text) < MIN_LEN:
        raise ValueError("新人格内容太短（至少 %d 字）" % MIN_LEN)
    if len(new_text) > MAX_LEN:
        raise ValueError("新人格内容超过 %d 字，请精简" % MAX_LEN)
    if new_text == old_text:
        raise ValueError("新人格与当前内容完全相同，不用提")
    return old_text, new_text


def split_diff(old: Any, new: Any) -> tuple[list[str], list[str]]:
    """按行给出 (新增行, 删除行)，用于摘要与预览。"""
    old_lines = normalize(old).splitlines()
    new_lines = normalize(new).splitlines()
    added: list[str] = []
    removed: list[str] = []
    for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:].strip())
        elif line.startswith("-"):
            removed.append(line[1:].strip())
    return added, removed


def build_preview(old: Any, new: Any, reason: Any = "") -> str:
    """给 /longmem review 列表看的短摘要（<=220 字）。"""
    old_text = normalize(old)
    new_text = normalize(new)
    added, removed = split_diff(old_text, new_text)
    head = "人格变更 +%d行/-%d行（%d→%d字）" % (
        len(added), len(removed), len(old_text), len(new_text))
    if added:
        head += "；加：%s" % " / ".join(added)[:60]
    if removed:
        head += "；删：%s" % " / ".join(removed)[:60]
    reason_text = " ".join(str(reason or "").split())
    if reason_text:
        head += "；理由：%s" % reason_text[:60]
    return head[:220]
