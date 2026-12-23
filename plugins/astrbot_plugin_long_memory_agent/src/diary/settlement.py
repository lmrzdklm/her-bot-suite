"""凌晨结算：只报事实，不替她做决定。

清单分几段：已经到期、快到期、寿命超过档位、剩余不多、刻骨铭心。
提醒频率按档位走（普通 1 天、重要 3 天、刻骨铭心 7 天），用 warnedAt 记。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .store import Entry
from .tiers import (
    downgrade_target,
    review_due,
    tier_of,
    total_lifetime_days,
    upgrade_target,
    warn_due,
)
from .view import date_label, entry_remaining_days, remaining_text

_UPGRADE_REPEAT = timedelta(days=7)
_DOWNGRADE_REPEAT = timedelta(days=3)


@dataclass
class Settlement:
    """一次结算的结果。"""

    text: str = ""
    warned: list[str] = field(default_factory=list)
    hinted: list[str] = field(default_factory=list)
    reviewed: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """有没有内容。"""
        return not self.text


def build(entries: list[Entry], now: datetime) -> Settlement:
    """把当前所有日记过一遍，生成结算清单。

    Args:
        entries: 全部未删除的日记。
        now: 结算时间。

    Returns:
        结算文本以及需要回写提醒时间的 id 列表。
    """
    expired: list[str] = []
    expiring: list[str] = []
    upgrades: list[str] = []
    downgrades: list[str] = []
    reviews: list[str] = []

    result = Settlement()

    for entry in entries:
        if entry.status == "deleted":
            continue
        tier = tier_of(entry.tier)
        remaining = entry_remaining_days(entry, now)
        frozen = entry.status == "shelved" and entry.shelve_reason == "fear"
        shelf_note = "（搁着）" if entry.status == "shelved" else ""

        if frozen:
            continue

        if remaining <= 0:
            expired.append(
                f"{date_label(entry.created_at, now)} · {tier.label}{shelf_note} · 已到期"
                f"　id={entry.id}"
            )
            continue

        if warn_due(remaining, entry.tier, entry.warned_at, now):
            expiring.append(f"{date_label(entry.created_at, now)} · {tier.label}{shelf_note} · {remaining_text(entry, now)}　id={entry.id}")
            result.warned.append(entry.id)

        total_days = total_lifetime_days(entry.tier, entry.extend_days)
        upgrade = upgrade_target(entry.tier, total_days)
        if upgrade and _due(entry.hinted_at, now, _UPGRADE_REPEAT):
            upgrades.append(
                f"{date_label(entry.created_at, now)} · {tier.label} · 已记 {total_days} 天"
                f" · 可以升到「{tier_of(upgrade).label}」　id={entry.id}"
            )
            result.hinted.append(entry.id)
        else:
            downgrade = downgrade_target(entry.tier, remaining)
            if downgrade and _due(entry.hinted_at, now, _DOWNGRADE_REPEAT):
                downgrades.append(
                    f"{date_label(entry.created_at, now)} · {tier.label} · {remaining_text(entry, now)}"
                    f" · 可以降到「{tier_of(downgrade).label}」　id={entry.id}"
                )
                result.hinted.append(entry.id)

        if review_due(entry.tier, entry.reviewed_at, now):
            reviews.append(
                f"{date_label(entry.created_at, now)} · 刻骨铭心 · {remaining_text(entry, now)}"
                f"　id={entry.id}"
            )
            result.reviewed.append(entry.id)

    lines: list[str] = ["【凌晨结算】"]
    sections = (
        ("【已经到期】", expired),
        ("【快到期的】", expiring),
        ("【寿命已经超过档位】", upgrades),
        ("【剩余不多了】", downgrades),
        ("【刻骨铭心】", reviews),
    )
    for title, items in sections:
        if not items:
            continue
        lines.append(title)
        lines.extend(f"- {item}" for item in items[:8])
        if len(items) > 8:
            lines.append(f"（还有 {len(items) - 8} 条没列出）")

    if len(lines) > 1:
        lines.append("（以上只是记录。看、延长、升档、降档、搁着、划掉，都由你自己决定。）")
        result.text = "\n".join(lines)
    return result


def _due(moment: datetime | None, now: datetime, every: timedelta) -> bool:
    """提醒节奏到了没有。"""
    if moment is None:
        return True
    return now - moment >= every
