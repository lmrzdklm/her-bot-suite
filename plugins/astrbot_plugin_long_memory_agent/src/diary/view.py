"""把日记渲染成「模糊视图」和「展开视图」。

模糊视图只给档位、日期、心情、一小段标题和 id；正文必须显式展开。
跨会话时按 ``share`` 字段收得更紧，避免把 A 群的私事带到 B 群。
"""

from __future__ import annotations

import re

from .store import Entry
from .tiers import (
    fuzzy_level,
    life_ratio,
    remaining_days,
    remaining_seconds,
    tier_of,
    total_lifetime_days,
)

_SPLIT = re.compile(r"[。！？!?；;，,\n]")


def date_label(moment, now) -> str:
    """写成「10月18日」，跨年时带上年份。"""
    if moment.year != now.year:
        return f"{moment.year}年{moment.month}月{moment.day}日"
    return f"{moment.month}月{moment.day}日"


def clock_label(moment, now) -> str:
    """写成「10-18 22:41」。"""
    return f"{moment.month:02d}-{moment.day:02d} {moment.hour:02d}:{moment.minute:02d}"


def short_title(content: str, limit: int = 16) -> str:
    """取正文第一小句，截断成短标题。

    Args:
        content: 日记正文。
        limit: 最多保留多少字。

    Returns:
        短标题，过长时以省略号结尾。
    """
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    if not text:
        return ""
    first = _SPLIT.split(text, maxsplit=1)[0].strip() or text
    if len(first) > limit:
        return first[:limit] + "…"
    return first


def entry_remaining_days(entry: Entry, now) -> float:
    """这条日记还剩多少天（已考虑「不敢看」冻结）。"""
    seconds = remaining_seconds(
        status=entry.status,
        shelve_reason=entry.shelve_reason,
        shelved_at=entry.shelved_at,
        expires_at_value=entry.expires_at,
        now=now,
    )
    return remaining_days(seconds)


def entry_ratio(entry: Entry, now) -> float:
    """剩余寿命比例。"""
    seconds = remaining_seconds(
        status=entry.status,
        shelve_reason=entry.shelve_reason,
        shelved_at=entry.shelved_at,
        expires_at_value=entry.expires_at,
        now=now,
    )
    return life_ratio(seconds, total_lifetime_days(entry.tier, entry.extend_days))


def remaining_text(entry: Entry, now) -> str:
    """「还剩 2 天」「已到期」这类事实描述。"""
    days = entry_remaining_days(entry, now)
    if days <= 0:
        return "已到期"
    if days < 1:
        return "还剩不到 1 天"
    return f"还剩 {int(days)} 天"


def fuzzy_line(entry: Entry, now) -> str:
    """一行模糊视图。

    剩余超过一半给心情 + 短标题；两成到一半只给心情；不到两成只剩心情或日期。

    Args:
        entry: 日记。
        now: 当前时间。

    Returns:
        例如 ``【刻骨铭心】10月18日 · 心里有点沉　他说自己失恋过　id=d3f2a1b4``。
    """
    tier = tier_of(entry.tier)
    level = fuzzy_level(entry_ratio(entry, now))
    mood = str(entry.mood or "").strip()
    title = short_title(entry.content)
    if level == "title":
        detail = "　".join(part for part in (mood, title) if part)
    elif level == "mood":
        detail = mood or title
    else:
        detail = mood
    head = f"【{tier.label}】{date_label(entry.created_at, now)}"
    if entry.status == "shelved":
        head += "（搁着）"
    if detail:
        head += f" · {detail}"
    return f"{head}　id={entry.id}"


def render_block(entries: list[Entry], now, limit: int = 8) -> str:
    """把若干条日记渲染成注入用的小块。

    Args:
        entries: 日记列表。
        now: 当前时间。
        limit: 最多几行。

    Returns:
        注入文本；没有条目时返回空串。
    """
    lines = [fuzzy_line(entry, now) for entry in entries[: max(1, limit)]]
    if not lines:
        return ""
    body = "\n".join(f"- {line}" for line in lines)
    return (
        "【你日记里的影子 · 只有模糊的印象】\n"
        f"{body}\n"
        "（这些只是印象。想看清哪一条就用 diary_expand；不想看就让它继续待着，不用勉强。"
        "刚发生的事要是值得留，就用 diary_write 记一条。）"
    )


def expand(entry: Entry, now, *, same_session: bool) -> str:
    """展开一条日记。

    Args:
        entry: 日记。
        now: 当前时间。
        same_session: 是否在写下它的会话里展开。

    Returns:
        给模型看的文本；跨会话且敏感时会收窄。
    """
    tier = tier_of(entry.tier)
    share = (entry.share or "guarded").strip()
    head = (
        f"【{tier.label}】{date_label(entry.created_at, now)} · "
        f"{remaining_text(entry, now)} / 共 {total_lifetime_days(entry.tier, entry.extend_days)} 天"
    )
    if entry.status == "shelved":
        reason = "不敢看" if entry.shelve_reason == "fear" else "没兴趣"
        head += f" · 搁着（{reason}）"

    if not same_session and share != "open":
        if share == "secret":
            return (
                f"{head}\n"
                "这条是她在别的会话里写下的，而且标了「只自己留着」。"
                "在这个会话里不展开，也别追问细节。"
            )
        excerpt = short_title(entry.content, 28)
        return (
            f"{head}\n"
            f"（这条记在别的会话，只能看到一个大概：{excerpt}）\n"
            "细节不在这个群说。"
        )

    lines = [head, f"正文：{entry.content}"]
    if entry.mood:
        lines.append(f"当时的心情：{entry.mood}")
    if entry.unsaid:
        lines.append(f"当时没说出口：{entry.unsaid}")
    if not same_session:
        lines.append("（这是从别的会话里翻出来的，说的时候注意分寸。）")
    return "\n".join(lines)


def mood_view(entry: Entry, now) -> str:
    """「按天数翻心情」用的一行，只给心情和日期。"""
    tier = tier_of(entry.tier)
    mood = str(entry.mood or "").strip() or "（没写心情）"
    return f"{date_label(entry.created_at, now)} · 【{tier.label}】{mood}　id={entry.id}"


def settlement_line(entry: Entry, now) -> str:
    """结算清单里的事实行。"""
    tier = tier_of(entry.tier)
    return (
        f"{date_label(entry.created_at, now)} · {tier.label} · "
        f"{remaining_text(entry, now)}　id={entry.id}"
    )
