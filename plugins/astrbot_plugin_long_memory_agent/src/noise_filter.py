"""群娱乐噪声过滤：签到 / 抽卡 / 表情包 / 称号 这类群聊规则不值得进长期记忆。

用户 2026-11-26 明确要求：不要记这一类信息。放在一个地方统一判断，
记忆网写入（memory_web._persist）与记忆提议（propose_memory_update）共用。
"""
from __future__ import annotations

# 2026-12-26 主人同意：把游戏/原神/崩铁/绝区零/月卡/米游社/群机器人指令类活动记忆
# 一并按噪声处理（旧记忆批量归档，新写入不再记）。
GAME_NOISE_PATTERNS = (
    # 二游及角色、玩法、账号
    "原神", "崩坏", "崩铁", "星铁", "星穹铁道", "绝区零", "米哈游", "米游社",
    "月卡", "小月卡", "原石", "卡池", "命座", "命之座", "圣遗物", "深渊",
    "鸣潮", "深塔", "崩三", "崩坏3", "B服", "渠道服", "648", "首充", "氪金",
    "复刻", "女皇套", "传说任务", "女皇", "卡妈", "白术", "水鸟",
    "打野", "副本", "联机关卡", "联机准备", "MVP", "王者荣耀", "塞尔达",
    "花亦山", "HPMA", "提瓦特小助手", "月谕模式",
    "瓦列里", "西风剑", "西风武器", "祭礼残章", "一命", "二命", "满命", "零命",
    "抽到", "新角色抽取",
    # 群机器人命令、绑定与面板
    "梦芙", "#扫码登录", "#刷新ck", "#刷新CK", "#全部记录", "#sl", "#瑞幸面板",
    "#加入群战", "#圣遗物", "#mys", "%更新面板", "*mys", "#绑定",
    "/烤群友", "/小猪配种", "/偷猪", "CQ:image", "stoken", "绑定Cookie",
    "绑定CK", "扫码登录", "命令面板", "面板更新", "登录失效",
    # 泛“游戏”活动；下面 GAME_KEEP_PATTERNS 里的正经工作/语言概念不算
    "游戏",
)

# 这些语境里提“游戏”是主人真要做的事（插画委托、语言概念、家庭牌局偏好），不归档。
GAME_KEEP_PATTERNS = (
    "插画", "Q版", "绘图", "绘制", "视觉规范", "语言游戏", "谐音", "歌词接龙",
    "牌类游戏", "游戏开发", "游戏设计", "游戏原声",
)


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
    # 2026-12-26 群消息撤回这类系统事件同样不是值得记的事
    "message_retraction", "撤回群消息", "撤回一条群消息",
)


def is_noise(text: str) -> bool:
    """命中一条即认为是群娱乐噪声。"""
    raw = str(text or "")
    if not raw:
        return False
    if any(p in raw for p in NOISE_PATTERNS):
        return True
    if any(p in raw for p in GAME_NOISE_PATTERNS):
        if any(k in raw for k in GAME_KEEP_PATTERNS):
            return False
        return True
    return False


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
