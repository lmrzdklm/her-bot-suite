# 插件任务分区与联动（2026-12-24）

her-bot-suite 的 18 个子插件按“主要任务”归到 6 个区，每个插件只归一个主区；
区与区之间能共用数据/事件/配置的，已经联动或列在“可补联动”。

## 分区总览

| 区 id | 区名 | 子插件 | 管什么 |
| --- | --- | --- | --- |
| identity | 身份与规则 | `astrbot_plugin_identity_guard` | 核心人格规则封存、sha256 校验、主人审批、越权留痕 |
| memory | 记忆与人格 | `astrbot_plugin_long_memory_agent` | 长程记忆、摘要压缩、人格、情绪、状态、主动发言、群聊回复 |
| social | 群聊互动与社交 | `astrbot_plugin_AstrNa`、`astrbot_plugin_pokepro`、`astrbot_plugin_denia_share`、`meme_manager`、`astrbot_plugin_memewiki` | 群/身份工具、戳一戳、分享链接解析、表情包、查梗 |
| content | B站与内容 | `astrbot_plugin_bilibili_ai_bot`、`astrbot_plugin_browse_bridge`、`astrbot_plugin_listen_music`、`astrbot_plugin_matsuko_cover`、`astrbot_plugin_qzone_ultra`、`astrbot_plugin_get_px` | B站日程/评论/动态、看过的视频进对话、听歌、AI 翻唱、QQ 空间、插画 |
| office | 文档与办公 | `astrbot_plugin_office_assistant` | 读写 Word/Excel/PPT/PDF |
| ops | 运维与治理 | `astrbot_plugin_auto_backup`、`astrbot_plugin_cost_control`、`astrbot_plugin_owner_config`、`astrbot_plugin_xiaoman_op` | 自动备份、token 预算、主人专属配置、手机小满命令通道 |

宿主 `astrbot_plugin_her_suite` 不在任何区，负责 18 个子插件的加载/停用/配置/生命周期。
`manifest.json` 的每个插件条目带 `zone: {id, name}`，构建脚本 `scripts/build_suite.py` 里
的 `ZONES` 是唯一登记处。

## 各 bot 当前启用

- **云端小鱼**：加载 16 个；`astrbot_plugin_qzone_ultra`、`astrbot_plugin_xiaoman_op` 被禁用/跳过。
- **手机小满**：加载 4 个：`bilibili_ai_bot`、`identity_guard`、`long_memory_agent`、`xiaoman_op`；
  其余在套件 `disabled_plugins` 里。

## 已落地联动

| 方向 | 联动内容 | 实现 |
| --- | --- | --- |
| identity ↔ memory | 封存规则与规则表互相校验 | guard 读同一 `memory.db` 的 `prompt_injections`；封存规则名若又出现在规则表，自动禁用该行并记 `denials.jsonl`；规则注入走独立 `on_llm_request` |
| content ↔ content | 看过的 B 站视频进对话 | `browse_bridge` 只读 `astrbot_plugin_bilibili_ai_bot/bilibot.sqlite3` 的 memories 表，不写对方库 |
| memory ↔ social | 表情/图片发送 | long_memory 的 `send_meme_sticker` 等工具与 meme_manager 的表情库/标记约定配合 |
| memory ↔ memory | 低频对话者不记（2026-12-24 新增） | 统一写入闸：提案工具 + 账本落库 + 人物档案/印象/记忆网人物节点；记忆插件内 `src/low_freq_gate.py` |
| ops ↔ 全部 | 手机运维 | `xiaoman_op` 读 `/sdcard/Download/DSH-Go/xiaoman-op/cmd.sh` 执行并镜像心跳/配置；被 long_memory 用来改规则表/配置 |
| ops ↔ 全部 | 备份 | `auto_backup` 备份 `data/config`、`data/plugin_data`、`data/plugins`，覆盖 memory.db、identity_guard 档案、各子插件配置 |
| ops ↔ 全部 | 成本 | `cost_control` 监测各插件 LLM 调用的 token/缓存 |
| 宿主 ↔ 全部 | 加载与启停 | her_suite 按 `manifest.json` 载入、按套件配置 `disabled_plugins` 跳过、转发子插件 handler/LLM 工具 |

## 可补联动（候补，尚未写代码）

1. **memory → matsuko_cover / listen_music**：点歌/翻唱/听歌工具目前并列注册，记忆插件没有
   直接调用它们的桥；价值中等。
2. **social(AstrNa) → memory**：AstrNa 的群身份/生日/名片元数据可同步进 long_memory 的人物档案。
3. **social(memewiki) → memory**：群梗解释结果可自动写入“梗库”，目前只有提示词层面的用梗闭环。
4. **content(get_px) → social(meme_manager)**：插画可进表情库候选。
5. **identity ↔ ops(owner_config)**：`/identity` 审批目前用 AstrBot ADMIN 权限，可统一到
   `owner_config` 的 `admins_id`。
6. **content(qzone_ultra) ↔ memory**：long_memory 自带 qzone 工具，与 qzone_ultra 能力重叠；
   当前处理是直接禁用 qzone_ultra，避免双发/冲突（归并，不是新增联动）。

## 维护约定

- 新增/移动子插件：先在 `scripts/build_suite.py` 的 `ZONES` 登记，再重新 `build_suite.py` 构建。
- 跨区联动优先用“只读共享数据 / 事件钩子 / 套件配置”，不直接写对方插件的库或私有状态。
- 任何把 prompt 规则做成硬执行的新功能，优先挂到写入闸/工具入口，而不是再堆一条提示词。
