# her-bot-suite — 两 bot 的插件与技能合一（AstrBot 单插件）

把云端小鱼（Tencent `43.139.214.83`）与小满（手机泡泡版）两边的 AstrBot 插件收进
**一个插件目录** `astrbot_plugin_her_suite`，并把 `video-digest` 技能一起带上。
一个 Star 类里载入 18 个 vendored 子插件，数据目录、配置文件名字全部沿用原名，
不搬数据；同一份包可在任何 AstrBot（云端 / 手机 / 新机器）上跑，缺运行环境的子插件
（例如只有手机才有的 `astrbot_plugin_xiaoman_op`）自动跳过。

## 目录

| 路径 | 说明 |
| --- | --- |
| `plugins/` | 从两个 bot 收集的 18 个子插件原始目录（含新增的 `astrbot_plugin_identity_guard`） |
| `skills/` | 随包技能（`video-digest`） |
| `src/` | 套件宿主 `main.py`、配置 schema、metadata |
| `scripts/build_suite.py` | 从 plugins/skills 构建 `suite/astrbot_plugin_her_suite/` |
| `scripts/install_suite.py` | 在 AstrBot 机器上迁移安装（备份旧插件、写禁用表） |
| `scripts/install_identity_guard.py` | 把核心人格规则从长程记忆规则表迁进封存档案（按 bot 分别跑） |
| `scripts/uninstall_suite.py` | 卸载套件并恢复旧插件目录 |
| `suite/astrbot_plugin_her_suite/` | 构建产物：可直接拷进 `data/plugins/` |
| `test/test_loader.py` | 用真实 AstrBot 4.29.4 核心做的加载/重载/停用测试 |

## 构建

```bash
cd /root/workspace/her-bot-suite
python3 scripts/build_suite.py
```

构建会自动：复制 18 个子插件 → 改写少量写死旧包名的绝对导入 → 合并 `requirements.txt`
（处理 aiohttp / pillow / httpx 等重复项）→ 生成 `manifest.json` → 带上技能。

## 安装到某个 AstrBot 实例

```bash
# 先干跑看它准备搬走哪些旧目录、启用哪些子插件
python3 scripts/install_suite.py --root /home/ubuntu/AstrBot --dry-run

# 实际安装（自动备份旧插件到 data/plugin_backups/her-suite-<时间>/）
python3 scripts/install_suite.py --root /home/ubuntu/AstrBot

# 需要时安装合并依赖（之后重启 AstrBot）
python3 scripts/install_suite.py --root ... --install-deps
```

- 旧启用状态取自 `data_v4.db` 的 `inactivated_plugins`；**没装在机器上的子插件、
  原先停用的子插件**会写进套件配置 `disabled_plugins`，保持原有行为。
  全新机器（一个旧插件都没有）则默认全部启用；旧机器要全开可加 `--force-all-enabled`。
- 旧插件目录会移出 `data/plugins` 到 `data/plugin_backups/`，不会与新套件双载。
- 套件自带的技能复制到 `data/skills/`，已存在的不覆盖。
- 回滚：`python3 scripts/uninstall_suite.py --root <AstrBot root>`（默认取最新备份）。

## 套件配置

`data/config/astrbot_plugin_her_suite_config.json`（配置 schema 在套件 `_conf_schema.json`）：

- `disabled_plugins`：子插件**原目录名**列表，例如 `["astrbot_plugin_phone_qq"]`，改后重载套件或重启。
- `install_skills`：启动时把套件自带技能补进 `data/skills`（默认 true，不覆盖已有）。

子插件自己的配置仍在 `data/config/<原目录名>_config.json`，原样读写，不用迁移。

## 任务分区与联动

18 个子插件按任务归 6 个区（详见 [docs/PLUGIN_ZONES.md](docs/PLUGIN_ZONES.md)）：

| 区 | 子插件 |
| --- | --- |
| 身份与规则 | identity_guard |
| 记忆与人格 | long_memory_agent |
| 群聊互动与社交 | AstrNa、pokepro、denia_share、meme_manager、memewiki |
| B站与内容 | bilibili_ai_bot、browse_bridge、listen_music、matsuko_cover、qzone_ultra、get_px |
| 文档与办公 | office_assistant |
| 运维与治理 | auto_backup、cost_control、owner_config、xiaoman_op |

已落地联动：identity_guard 与 long_memory 共用规则库/冲突检测；browse_bridge 只读
bilibili_ai_bot 库把看过的视频带进对话；xiaoman_op / auto_backup / cost_control 覆盖全部
子插件；宿主 her_suite 按 manifest（条目带 `zone` 字段）加载与停用。候补联动见文档。

## 机制（给维护者）

AstrBot 一个插件目录只认一个 Star 类。宿主 `main.py` 在 `HerSuitePlugin.__init__` 里：

1. 按 `manifest.json` 导入 `data.plugins.astrbot_plugin_her_suite.vendored.<子插件>.main`；
2. 为每个子插件建 `StarMetadata`（`_SuiteBoundMetadata`，`activated` 跟随套件），
   并把它从 `star_registry` 移除，面板里只显示一个套件；
3. 按原 loader 的方式实例化子插件、把该子插件前缀下的 handler / LLM 工具用
   `functools.partial` 绑到子插件实例；配置文件按 `data/config/<原目录名>_config.json` 加载；
4. `initialize()` 依次调用子插件 `initialize()`（并补装技能），`terminate()` 反向调用；
5. 单个子插件导入/实例化失败只记日志并回滚该子插件的注册，不影响其他子插件。

已知取舍：
- 面板只列套件本身；子插件配置请直接改文件。子插件 handler 归属仍保留原名（`plugin_set`
  白名单继续生效），但日志可能汇到套件 logger。
- 子插件代码一并打包，升级子插件需改 `plugins/` 后重新构建。
- `astrbot_plugin_xiaoman_op` 需要手机上的 `/sdcard/Download/DSH-Go/xiaoman-op`，
  其他机器自动跳过。
- 只在 AstrBot 4.29.4 上实测；更老的版本没有 `register_star`/metadata 生命周期差异时
  可能需要小改。


## 身份与规则封存（astrbot_plugin_identity_guard）

把核心人格规则从「长程记忆里可改写的提示词条目」升级为**封存档案**：
- 规则存在 `data/plugin_data/astrbot_plugin_identity_guard/archive.json`，`seal.json`
  存 sha256；每次请求由插件注入系统提示词，校验不过自动回退到 `backup/good.*` 并写
  `denials.jsonl`；
- 角色想给自己立新规矩只能用 `propose_identity_rule` 工具申报，进 `pending.jsonl`，
  不会直接生效；
- 主人命令 `/identity`：`list`、`verify`、`pending`、`approve <id>`、`reject <id>`
  （只有管理员可用，改动写入 `revisions.jsonl`）；
- 若受保护的规则名又出现在长程记忆 `prompt_injections` 里，插件会禁用那一行并记入
  `denials.jsonl`，避免重复注入或覆盖；
- 迁移用 `scripts/install_identity_guard.py --root <AstrBot 根> --bot <名字>`，
  默认只挑当前启用的核心规则（人设铁律 / 关系边界 / 规矩 / 查证 / 身份边界），原内容
  备份到 `migrated_from_db.json`。

影子模式：`data/config/astrbot_plugin_identity_guard_config.json` 里 `shadow: true`
只写 `shadow.jsonl`、不改提示词，便于先观察。
