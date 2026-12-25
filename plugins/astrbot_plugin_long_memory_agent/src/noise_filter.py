"""群娱乐噪声过滤：签到 / 抽卡 / 表情包 / 称号 这类群聊规则不值得进长期记忆。

用户 2026-11-26 明确要求：不要记这一类信息。放在一个地方统一判断，
记忆网写入（memory_web._persist）与记忆提议（propose_memory_update）共用。
"""
from __future__ import annotations

NOISE_PATTERNS = (
    "签到", "打卡", "积分", "抽卡", "抽奖", "保底", "大保底", "歪了", "出货",
    "表情包", "称号", "扭蛋", "许愿池", "抽卡记录", "盲盒", "掉落",
)

# 2026-12-17 规则联动：主人「不记机器人自己的事」——
# 插件/部署/模型渠道/接口报错/工具名/配置项/服务器操作/日志/任务ID 一律不记。
# 只收「机器人自身运行细节」的短语，避免误伤真人聊硬件/模型的观点（那些记「谁在关心什么」）。
# 注意：这套不用于技能审计（自学习技能如「配置报告」本身就会提到这些词，是给主人用的本事）。
BOT_SELF_PATTERNS = (
    "长程记忆", "插件状态", "插件掉线", "插件未安装", "插件缺失", "插件加载", "插件版本",
    "接口报错", "接口错误", "接口异常", "接口不可用", "模型渠道", "模型不可用", "模型配置",
    "工具名", "工具可用性", "工具调用", "配置项", "配置坑", "配置文件",
    "服务器操作", "服务器重启", "日志", "任务ID", "任务 ID",
    "端口", "进程", "docker", "容器", "systemd", "embedding", "provider",
)


def is_noise(text: str) -> bool:
    """命中一条即认为是群娱乐噪声。"""
    raw = str(text or "")
    if not raw:
        return False
    return any(p in raw for p in NOISE_PATTERNS)


def is_bot_self(text: str) -> bool:
    """命中一条即认为是「机器人自己的运行细节」（插件/接口/模型渠道/日志/任务ID…）。"""
    raw = str(text or "")
    if not raw:
        return False
    low = raw.lower()
    return any(p.lower() in low for p in BOT_SELF_PATTERNS)


def violates_memory_rules(text: str) -> bool:
    """群娱乐噪声或机器人自身细节 → 按规则不该进记忆。"""
    return is_noise(text) or is_bot_self(text)


# 2026-12-26 借 DSH 两款记忆插件升级：
# 1) 问句不当偏好：带问号/疑问口气的话不是陈述，别自动记成偏好。
# 2) 显式「不用记」：主人明确说别记就跳过，不写自动记忆。
QUESTION_ENDINGS = ("？", "?", "吗", "呢", "是不是", "有没有", "要不要", "喜不喜欢",
                    "对不对", "好不好", "行不行", "怎么", "为什么", "哪")
EXPLICIT_FORGET = (
    "不用记", "不要记", "别记", "不用记住", "不要记住", "别记住", "不必记",
    "不需要记", "这个不用记", "这条不用记", "不用写进记忆", "不要写进记忆",
    "别写进记忆", "忘了吧", "不用留", "别留",
)


def is_question_preference(kind: str, quote: str, source_text: str = "") -> bool:
    """偏好类记忆的证据若是问句，则不应自动记成偏好。"""
    if str(kind or "").strip().lower() not in ("preference", "喜好", "偏好"):
        return False
    text = " ".join(str(quote or source_text or "").split())
    if not text:
        return False
    return text.endswith(QUESTION_ENDINGS) or any(
        mark in text for mark in ("？", "?"))


def is_explicit_forget(text: str) -> bool:
    """主人显式说「不用记/别记」。"""
    raw = str(text or "")
    if not raw:
        return False
    return any(phrase in raw for phrase in EXPLICIT_FORGET)
