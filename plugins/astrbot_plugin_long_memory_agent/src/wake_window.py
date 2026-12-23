"""合并窗口时长：按「第一条消息字数」动态决定等多久。

短消息（对方大概还没说完）多等一会儿；长文（一次发了一大段）尽快回。
算出来的时长还要受「从第一条起最多等 wake_merge_max_seconds」的上限约束。

纯函数，不依赖 astrbot，方便单测。
"""


def window_seconds(
    base: float,
    cap: float,
    first_len: int,
    elapsed: float,
    *,
    short_chars: int = 6,
    short_factor: float = 1.6,
    long_chars: int = 40,
    long_factor: float = 0.4,
    floor: float = 0.1,
) -> float:
    """返回这一轮要等的秒数。

    base: 配置的 wake_merge_seconds（<=0 表示关闭合并窗口，原样返回）
    cap:  wake_merge_max_seconds（从第一条消息起的总上限）
    first_len: 缓冲区第一条消息的字符数（图片消息为 0）
    elapsed: 从第一条消息到现在已经过的秒数
    """
    base = float(base or 0)
    if base <= 0:
        return base
    if first_len and first_len <= short_chars:
        window = base * short_factor
    elif first_len >= long_chars:
        window = base * long_factor
    else:
        window = base
    cap = float(cap or 0)
    if cap > 0:
        remaining = cap - float(elapsed or 0)
        window = min(window, remaining)
    return max(floor, window)
