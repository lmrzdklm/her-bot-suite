# -*- coding: utf-8 -*-
"""压缩闸：只在「闲置边界」整理记忆（借 qq-dsh-bridge 的 idleCompactV2 思路）。

来历：bridge 把上下文压缩从「对话中按 token 阈值触发」改成「会话安静后的一次性边界压缩」，
理由是压缩会改写历史前缀、让 provider 的 KV cache 整段失效（实测单步 45~55 秒）。
我们的记忆压缩不是 DSH 上下文，但同一个道理成立：**聊天正热的时候别拿模型去压记忆**
——多花一次调用、还可能在对话最需要上下文的时候把摘要改掉。所以：

- 会话最近有消息（未安静满 idle_seconds）→ 不压；
- 一轮对话只压一次：上次压过之后又有新消息，才允许再压（compacted_at < last_activity）；
- 显式请求（切换上下文详细程度、退出前、用户 `/longmem compress`）可以 force 绕开。

纯逻辑模块：不 import 插件内其它模块、不碰数据库、不抛异常。
"""
from __future__ import annotations
from .common import to_num as _num




def decide(*, now_ts, last_activity_ts, compacted_at=0.0, idle_seconds=1800,
           pending_count=None, min_pending=1, force=False) -> dict:
    """判断这一刻该不该压这个会话。

    返回 {go, reason, note}。reason 取值：
      force / no_activity / already_compacted / active / growth / ok / disabled

    参数：now_ts=现在（epoch 秒）；last_activity_ts=会话最后一条消息时间（0=没有消息）；
    compacted_at=上次压缩时间（0=没压过）；idle_seconds=安静多久算闲置边界；
    pending_count=待压条数（None=不参与判断）；min_pending=至少几条才值得压。
    任何坏输入都按「不压」处理（宁可不压，也不要在聊天中压）。
    """
    try:
        if bool(force):
            return {"go": True, "reason": "force", "note": "显式请求，跳过闲置门"}
        now = _num(now_ts)
        idle = _num(idle_seconds)
        # 没给（None）用默认 30 分钟；显式给 0/负数＝不设闲置门（方便测试/强制）
        idle = 1800.0 if idle is None else max(0.0, idle)
        last = _num(last_activity_ts)
        if now is None:
            return {"go": False, "reason": "no_activity", "note": "现在时间读不到，本轮不压"}
        if last is None or last <= 0:
            return {"go": False, "reason": "no_activity",
                    "note": "这个会话还没有消息，不用压"}
        last_compacted = _num(compacted_at)
        last_compacted = 0.0 if last_compacted is None or last_compacted < 0 else last_compacted
        if last_compacted > 0 and last <= last_compacted:
            return {"go": False, "reason": "already_compacted",
                    "note": "上次压缩后没有新消息，一轮只压一次"}
        quiet = now - last
        if quiet < idle:
            return {"go": False, "reason": "active",
                    "note": "会话刚有消息（安静 %.0f 分钟 < %.0f 分钟），不压"
                            % (max(0.0, quiet) / 60.0, idle / 60.0)}
        count = _num(pending_count)
        min_count = _num(min_pending)
        min_count = 1.0 if min_count is None or min_count < 0 else min_count
        if count is not None and count < min_count:
            return {"go": False, "reason": "growth",
                    "note": "待压 %d 条 < 门槛 %d 条，先不压" % (int(count), int(min_count))}
        return {"go": True, "reason": "ok",
                "note": "已安静 %.0f 分钟，允许做一次边界压缩" % (max(0.0, quiet) / 60.0)}
    except Exception:  # 纯逻辑模块不抛异常
        return {"go": False, "reason": "error", "note": "压缩闸判断异常，本轮不压"}


def log_line(scope_id, decision) -> str:
    """一行中文日志；scope_id 只取前 8 位。坏输入也能返回字符串。"""
    try:
        data = decision if isinstance(decision, dict) else {}
        sid = str(scope_id or "")[:8]
        return "长程记忆：压缩闸 %s → %s（%s）" % (
            sid or "?", "压" if data.get("go") else "不压",
            str(data.get("note") or data.get("reason") or ""))
    except Exception:
        return "长程记忆：压缩闸判断异常，本轮不压"
