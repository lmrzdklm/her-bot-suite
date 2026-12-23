"""日记档位、寿命与提示规则。

三档参数与四条配套规则：

- 寿命从写下那天算，是绝对时长，不跟「最后一次想起」走；
- 翻看不续命，只有明确延长才加天数；
- 同一天内只算一次延长；
- 升档 / 降档都按新档位的初始寿命重算，不在旧寿命上叠加。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

DAY = timedelta(days=1)


@dataclass(frozen=True)
class Tier:
    """一个日记档位的全部参数。"""

    key: str
    label: str
    base_days: int
    extend_days: int
    upgrade_after_days: int | None
    upgrade_to: str | None
    downgrade_below_days: int | None
    downgrade_to: str | None
    warn_window_days: int
    warn_every_days: int
    review_every_days: int


TIERS: dict[str, Tier] = {
    "normal": Tier(
        key="normal",
        label="普通",
        base_days=7,
        extend_days=3,
        upgrade_after_days=13,
        upgrade_to="important",
        downgrade_below_days=None,
        downgrade_to=None,
        warn_window_days=3,
        warn_every_days=1,
        review_every_days=0,
    ),
    "important": Tier(
        key="important",
        label="重要",
        base_days=21,
        extend_days=7,
        upgrade_after_days=60,
        upgrade_to="unforgettable",
        downgrade_below_days=10,
        downgrade_to="normal",
        warn_window_days=10,
        warn_every_days=3,
        review_every_days=0,
    ),
    "unforgettable": Tier(
        key="unforgettable",
        label="刻骨铭心",
        base_days=90,
        extend_days=30,
        upgrade_after_days=None,
        upgrade_to=None,
        downgrade_below_days=30,
        downgrade_to="important",
        warn_window_days=30,
        warn_every_days=7,
        review_every_days=7,
    ),
}

_ALIASES = {
    "normal": "normal",
    "普通": "normal",
    "一般": "normal",
    "important": "important",
    "重要": "important",
    "unforgettable": "unforgettable",
    "刻骨铭心": "unforgettable",
    "铭心": "unforgettable",
}
"""工具参数里允许写中文档位名。"""


def tier_of(key: str | None) -> Tier:
    """把档位名（中英文都行）归一成 :class:`Tier`，未知值按普通处理。

    Args:
        key: 档位键或中文名。

    Returns:
        对应的档位定义。
    """
    normalized = _ALIASES.get(str(key or "").strip(), "normal")
    return TIERS[normalized]


def expires_at(created_at: datetime, tier_key: str, extend_days: int) -> datetime:
    """按档位初始寿命 + 已延长天数算出绝对到期时间。

    Args:
        created_at: 写下这条日记的时间。
        tier_key: 档位键。
        extend_days: 已经延长过的天数。

    Returns:
        到期时间。
    """
    tier = tier_of(tier_key)
    return created_at + timedelta(days=tier.base_days + max(0, int(extend_days or 0)))


def total_lifetime_days(tier_key: str, extend_days: int) -> int:
    """当前配置下的总寿命天数（初始 + 已延长）。"""
    tier = tier_of(tier_key)
    return tier.base_days + max(0, int(extend_days or 0))


def remaining_seconds(
    *,
    status: str,
    shelve_reason: str,
    shelved_at: datetime | None,
    expires_at_value: datetime,
    now: datetime,
) -> float:
    """算剩余寿命（秒）。

    因为「不敢看」而搁着的日记会冻结计时；「没兴趣」照常衰减。

    Args:
        status: active / shelved / deleted。
        shelve_reason: fear / bored。
        shelved_at: 搁着的时间。
        expires_at_value: 到期时间。
        now: 当前时间。

    Returns:
        剩余秒数，可能为负。
    """
    if status == "shelved" and shelve_reason == "fear" and shelved_at is not None:
        return (expires_at_value - shelved_at).total_seconds()
    return (expires_at_value - now).total_seconds()


def remaining_days(remaining_s: float) -> float:
    """把剩余秒数换成天。"""
    return remaining_s / 86400.0


def life_ratio(remaining_s: float, total_days: int) -> float:
    """剩余寿命占总寿命的比例，用于决定模糊视图给到多细。"""
    if total_days <= 0:
        return 0.0
    ratio = remaining_s / (total_days * 86400.0)
    return max(0.0, min(1.0, ratio))


def fuzzy_level(ratio: float) -> str:
    """按剩余比例给出模糊视图的详细程度。

    Args:
        ratio: 剩余寿命比例。

    Returns:
        ``title``（心情 + 短标题）、``mood``（只给心情）、``bare``（只剩日期）。
    """
    if ratio > 0.5:
        return "title"
    if ratio > 0.2:
        return "mood"
    return "bare"


def upgrade_target(tier_key: str, total_days: int) -> str | None:
    """寿命超过档位阈值时，返回建议升到的档位。"""
    tier = tier_of(tier_key)
    if tier.upgrade_to and tier.upgrade_after_days is not None:
        if total_days > tier.upgrade_after_days:
            return tier.upgrade_to
    return None


def downgrade_target(tier_key: str, remaining_days_value: float) -> str | None:
    """剩余寿命低于阈值时，返回建议降到的档位。"""
    tier = tier_of(tier_key)
    if tier.downgrade_to and tier.downgrade_below_days is not None:
        if remaining_days_value < tier.downgrade_below_days:
            return tier.downgrade_to
    return None


def warn_due(remaining_days_value: float, tier_key: str, warned_at: datetime | None, now: datetime) -> bool:
    """这条日记现在该不该报「快到期」。

    Args:
        remaining_days_value: 剩余天数。
        tier_key: 档位键。
        warned_at: 上次提醒时间。
        now: 当前时间。

    Returns:
        是否到了提醒节奏。
    """
    tier = tier_of(tier_key)
    if remaining_days_value > tier.warn_window_days:
        return False
    if warned_at is None:
        return True
    return now - warned_at >= timedelta(days=tier.warn_every_days)


def review_due(tier_key: str, reviewed_at: datetime | None, now: datetime) -> bool:
    """刻骨铭心的日记是否到了可以再看一眼的时间。"""
    tier = tier_of(tier_key)
    if tier.review_every_days <= 0:
        return False
    if reviewed_at is None:
        return True
    return now - reviewed_at >= timedelta(days=tier.review_every_days)
