# -*- coding: utf-8 -*-
"""群聊机器人闸门（2026-12-01 立，2026-12-17 主人改口径）。

2026-12-17 主人口径：
- **官方机器人**（群里的签到机/面板机/uid 播报，如猫窝的梦芙 2854214469）：
  整条不管——不记录、不回复、连 @ 也拦下（省资源、防脏数据）。
- **其他智能体**（别的 AI 伙伴/bot）的发言：**可以记**，所以不再在 ingest 前整条丢掉；
  回不回仍按唤醒规则走（非 @ 不主动接话，防套娃）。

原来 2026-12-01 的 is_other_bot 是「别的机器人一律不理」；现在拆成
is_official_bot（只管官方机器人）与原来的 is_other_bot（保留给兼容/日志用）。
"""
from __future__ import annotations

# 自己家的号照常理：2164057009 是小鱼，1993593364 是小满
OWN_BOT_IDS = frozenset({"2164057009", "1993593364"})

# 官方机器人：猫窝的梦芙 2854214469（签到/面板/uid/抽卡播报）
# 名字兜底给同类的签到机/面板机；名字不可靠，主判据是 id + is_robot。
OFFICIAL_BOT_IDS = frozenset({"2854214469"})
OFFICIAL_BOT_NAMES = ("梦芙", "签到机", "面板机")


def is_other_bot(sender_id, is_robot, own_ids=OWN_BOT_IDS) -> bool:
    """这个发言人是不是「别的机器人」。自家号永远不算，协议端没查到也当人。"""
    sid = str(sender_id or "").strip()
    if not sid or sid in set(own_ids or ()):
        return False
    return bool(is_robot)


def is_official_bot(sender_id, is_robot, sender_name="", own_ids=OWN_BOT_IDS,
                    official_ids=OFFICIAL_BOT_IDS,
                    official_names=OFFICIAL_BOT_NAMES) -> bool:
    """是不是官方机器人（签到机/面板机/梦芙这类）。

    判据：自家号永远不算；id 在白名单里直接算；否则必须是协议端 is_robot=True
    且名字命中官方名（防真人同名误伤）。
    """
    sid = str(sender_id or "").strip()
    if not sid or sid in set(own_ids or ()):
        return False
    if sid in set(official_ids or ()):
        return True
    if not is_robot:
        return False
    name = str(sender_name or "")
    return any(part and part in name for part in (official_names or ()))


def should_ignore_group_message(*, sender_id, is_robot, is_group, sender_name="",
                                is_wake=False, own_ids=OWN_BOT_IDS,
                                official_ids=OFFICIAL_BOT_IDS,
                                official_names=OFFICIAL_BOT_NAMES) -> bool:
    """群聊里要不要整条不理（@ 也照样不理）——只拦官方机器人。

    - 私聊不管
    - 自家号照常
    - 其他智能体不算（可记；回复仍走唤醒规则）
    - is_wake 只用于日志区分：唤醒消息更要拦，因为会直接触发 LLM 回复
    """
    if not is_group:
        return False
    return is_official_bot(sender_id, is_robot, sender_name, own_ids,
                           official_ids, official_names)
