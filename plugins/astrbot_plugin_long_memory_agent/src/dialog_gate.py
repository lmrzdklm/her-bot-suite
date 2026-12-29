"""除主人外的消息只在“对话时”才记（2026-12-29 主人定）。

规则：
- 主人（owner_ids）、自己、自家 bot（小鱼/小满）始终照记；
- 私聊（一对一）算对话，照记；
- 群里 @/唤醒 机器人 = 对话开始，照记；
- 群里在最近对话窗口内（bot 被叫过或说过话）的其他消息也照记；
- 其余群友闲聊不记。
"""

OWN_BOT_IDS = frozenset({"2164057009", "1993593364"})


def _norm(values) -> set[str]:
    return {str(x).strip() for x in (values or ()) if str(x).strip()}


def starts_dialog(*, sender_id, self_id, owner_ids, is_private: bool,
                  is_wake: bool, own_bot_ids=OWN_BOT_IDS) -> bool:
    """这条消息是否开启/延续一段与 bot 的对话。"""
    sid = str(sender_id or "").strip()
    if is_private or is_wake:
        return True
    if not sid:
        return False
    if sid == str(self_id or "").strip() or sid in set(own_bot_ids):
        return True
    return sid in _norm(owner_ids)


def should_record(*, sender_id, self_id, owner_ids, is_private: bool,
                  is_wake: bool, in_dialog: bool, enabled: bool = True,
                  own_bot_ids=OWN_BOT_IDS) -> bool:
    """这条消息要不要进记忆库。"""
    if not enabled:
        return True
    sid = str(sender_id or "").strip()
    if not sid:
        return True
    if sid == str(self_id or "").strip() or sid in set(own_bot_ids):
        return True
    if sid in _norm(owner_ids):
        return True
    if is_private or is_wake:
        return True
    return bool(in_dialog)
