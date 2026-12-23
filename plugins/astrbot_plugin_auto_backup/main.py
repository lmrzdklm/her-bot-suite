import asyncio
import os
import shutil
import tarfile
from datetime import datetime, timedelta

from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_data_path


class AutoBackupPlugin(Star):
    """每日自动备份 AstrBot 数据。

    每天凌晨自动打包备份（排除缓存/日志/前端），
    自动清理旧备份只保留最近 N 份。
    也支持命令手动触发。
    """

    BACKUP_DIR = '/home/ubuntu/backups'
    KEEP = 7          # 保留份数
    RUN_HOUR = 4      # 每天几点备份（24小时制）

    # 排除：缓存、日志、前端静态、编译产物（都能重新生成，没必要备份）
    EXCLUDE = {'temp', 'logs', 'dist', 'removed_plugins', '__pycache__'}

    # 必须备份的核心内容
    INCLUDE = [
        'cmd_config.json', 'user_preferences.json', 'mcp_server.json',
        'plugins.json', 'skills.json',
        'data_v4.db', 'data_v4.db-wal', 'data_v4.db-shm',
        'plugin_data', 'plugins', 'config',
        'attachments', 'knowledge_base', 'workspaces', 't2i_templates',
    ]

    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self._task = None

    async def initialize(self):
        os.makedirs(self.BACKUP_DIR, exist_ok=True)
        self._task = asyncio.create_task(self._scheduler())
        print(f'[AutoBackup] 已启动：每天 {self.RUN_HOUR}:00 备份，保留最近 {self.KEEP} 份')

    async def terminate(self):
        if self._task:
            self._task.cancel()

    async def _scheduler(self):
        while True:
            now = datetime.now()
            target = now.replace(hour=self.RUN_HOUR, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            wait = (target - now).total_seconds()
            await asyncio.sleep(wait)
            try:
                # 放线程池跑，避免阻塞事件循环
                loop = asyncio.get_running_loop()
                path = await loop.run_in_executor(None, self._do_backup)
                if path:
                    self._cleanup()
            except Exception as e:
                print(f'[AutoBackup] 备份失败: {type(e).__name__}: {e}')

    def _do_backup(self):
        data = get_astrbot_data_path()
        ts = datetime.now().strftime('%Y%m%d_%H%M')
        out = os.path.join(self.BACKUP_DIR, f'astrbot_auto_{ts}.tar.gz')

        def filt(info):
            name = os.path.basename(info.name)
            if name in self.EXCLUDE:
                return None
            return info

        with tarfile.open(out, 'w:gz') as tar:
            for item in self.INCLUDE:
                src = os.path.join(data, item)
                if os.path.exists(src):
                    tar.add(src, arcname=item, filter=filt)

        size_mb = os.path.getsize(out) / 1024 / 1024
        print(f'[AutoBackup] ✅ 备份完成: {os.path.basename(out)} ({size_mb:.1f} MB)')
        return out

    def _cleanup(self):
        try:
            files = sorted(
                f for f in os.listdir(self.BACKUP_DIR)
                if f.startswith('astrbot_auto_') and f.endswith('.tar.gz')
            )
            while len(files) > self.KEEP:
                old = files.pop(0)
                os.remove(os.path.join(self.BACKUP_DIR, old))
                print(f'[AutoBackup] 已清理旧备份: {old}')
        except Exception as e:
            print(f'[AutoBackup] 清理失败: {e}')

    # ---------- 命令 ----------
    def _is_owner(self, event: AstrMessageEvent) -> bool:
        try:
            cfg = self.context.get_config()
            owners = {str(x) for x in cfg.get('admins_id', [])}
            return str(event.get_sender_id()) in owners
        except Exception:
            return False

    @filter.command("backup")
    async def on_backup(self, event: AstrMessageEvent):
        """手动备份 / 查看备份列表"""
        if not self._is_owner(event):
            await event.send(MessageChain().plain('⛔ 只有主人才能用。'))
            return

        text = event.message_str.strip().split()
        sub = text[1].lower() if len(text) > 1 else 'now'

        if sub == 'list':
            files = sorted(
                f for f in os.listdir(self.BACKUP_DIR)
                if f.endswith('.tar.gz')
            )
            if not files:
                await event.send(MessageChain().plain('还没有备份文件。'))
                return
            lines = []
            for f in files[-8:]:
                sz = os.path.getsize(os.path.join(self.BACKUP_DIR, f)) / 1024 / 1024
                lines.append(f'  {f}  ({sz:.1f} MB)')
            await event.send(MessageChain().plain(
                f'📦 备份列表（共 {len(files)} 份）:\n' + '\n'.join(lines)))
            return

        await event.send(MessageChain().plain('⏳ 正在备份，请稍候…'))
        loop = asyncio.get_running_loop()
        try:
            path = await loop.run_in_executor(None, self._do_backup)
            self._cleanup()
            sz = os.path.getsize(path) / 1024 / 1024
            await event.send(MessageChain().plain(
                f'✅ 备份完成\n{os.path.basename(path)}\n{sz:.1f} MB'))
        except Exception as e:
            await event.send(MessageChain().plain(f'❌ 备份失败: {type(e).__name__}: {e}'))
