"""已确认的表情投递记录（内存限长，可选落盘）。

2026-12-27 表情包联动：传 ``path`` 时把投递记录原子写到 JSON，
长程记忆插件只读它当「最近发过哪些表情 / 谁爱用哪类」的素材。
默认 ``path=None`` 仍是纯内存，不影响既有调用与单测。
"""

import json
import os
import tempfile
import time
from collections import OrderedDict


class DeliveryHistory:
    """为每个会话分别保留近期成功投递记录。"""

    def __init__(self, max_sessions=128, max_records=10, ttl=3600, path=None):
        self.max_sessions = max_sessions
        self.max_records = max_records
        self.ttl = ttl
        self.path = os.fspath(path) if path else None
        self._sessions = OrderedDict()
        if self.path:
            self._load()

    def _load(self):
        try:
            raw = json.loads(open(self.path, encoding="utf-8").read())
        except (OSError, ValueError):
            return
        sessions = raw.get("sessions") if isinstance(raw, dict) else None
        if not isinstance(sessions, dict):
            return
        now_wall, now_mono = time.time(), time.monotonic()
        for origin, entry in sessions.items():
            if not origin or not isinstance(entry, dict):
                continue
            saved_at = float(entry.get("saved_at") or 0)
            age = max(0.0, now_wall - saved_at)
            if age >= self.ttl:
                continue
            records = [dict(r) for r in (entry.get("records") or [])
                       if isinstance(r, dict)][-self.max_records:]
            if records:
                self._sessions[origin] = (now_mono - age, records)
        while len(self._sessions) > self.max_sessions:
            self._sessions.popitem(last=False)

    def _save(self):
        if not self.path:
            return
        try:
            data = {"sessions": {
                origin: {"saved_at": time.time(), "records": [dict(r) for r in records]}
                for origin, (_stamp, records) in self._sessions.items()
            }}
            root = os.path.dirname(self.path) or "."
            os.makedirs(root, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".delivery-", suffix=".tmp", dir=root)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except OSError:
            pass

    def record(self, origin: str, record: dict) -> None:
        """追加一张已确认投递的图片，不保留路径或消息文本。

        Args:
            origin: 会话标识，不会发送给选图后端。
            record: 公开分类、候选 ID 及内容指纹。
        """
        if not origin:
            return
        now = time.monotonic()
        existing = self._sessions.pop(origin, (now, []))
        records = existing[1] if now - existing[0] < self.ttl else []
        records = [*records, dict(record)][-self.max_records :]
        self._sessions[origin] = (now, records)
        while len(self._sessions) > self.max_sessions:
            self._sessions.popitem(last=False)
        self._save()

    def recent(self, origin: str) -> list[dict]:
        """返回该会话尚未过期的投递记录副本。

        Args:
            origin: 会话标识。

        Returns:
            近期记录；历史未知时返回空列表。
        """
        existing = self._sessions.get(origin)
        if existing is None:
            return []
        if time.monotonic() - existing[0] >= self.ttl:
            self._sessions.pop(origin, None)
            return []
        return [dict(item) for item in existing[1]]
