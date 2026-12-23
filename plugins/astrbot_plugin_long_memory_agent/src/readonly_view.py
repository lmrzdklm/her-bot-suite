# -*- coding: utf-8 -*-
"""外部状态只读视图 + 本地只读面板（2026-12-22 借 companion 的 external 模式）。

- `snapshot(sources)` 只读读取外部状态 JSON，绝不写盘；
- `ReadOnlyPanel` 只允许绑定 127.0.0.1/localhost；
  GET /api/state 返回快照，GET /api/commands 列 pending，
  POST /api/commands 只把命令写进队列（由宿主另行 consume），不直接改状态；
- 面板无鉴权，因此硬性拒绝非回环地址（不能绑 0.0.0.0）。
"""
from __future__ import annotations

import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlsplit

from .command_queue import CommandQueue


def is_loopback_host(host: str) -> bool:
    text = str(host or "").strip().strip("[]").casefold()
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def default_sources(plugin_root: Path | str) -> dict[str, Path]:
    """插件数据目录 → 几个常见状态文件的只读位置。"""
    root = Path(plugin_root)
    return {
        "state_core": root.parent / "state_core" / "state.json",
        "life_state": root / "life_state.json",
        "body_state": root / "body_state.json",
        "hobby_projects": root / "hobby_projects.json",
    }


def snapshot(sources: Mapping[str, Any], *, max_bytes: int = 2_000_000) -> dict[str, Any]:
    """只读快照：文件缺失/非法/过大一律跳过，不抛错、不写盘。"""
    out: dict[str, Any] = {}
    for name, path in dict(sources).items():
        candidate = Path(path)
        try:
            if not candidate.is_file() or candidate.stat().st_size > max_bytes:
                continue
            out[str(name)] = json.loads(candidate.read_text(encoding="utf-8"))
        except Exception:
            continue
    return out


class ReadOnlyPanel:
    def __init__(self, snapshot_fn: Callable[[], dict[str, Any]], queue: CommandQueue, *,
                 host: str = "127.0.0.1", port: int = 8766) -> None:
        if not is_loopback_host(host):
            raise ValueError("只读面板只允许绑定本机回环地址（127.0.0.1 / localhost）")
        self.host = host
        self._port = int(port)
        self.snapshot_fn = snapshot_fn
        self.queue = queue
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self._port

    def start(self) -> "ReadOnlyPanel":
        panel = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401 静默
                return

            def _json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                if path == "/api/state":
                    try:
                        payload = panel.snapshot_fn()
                    except Exception as error:  # noqa: BLE001
                        self._json(500, {"ok": False, "error": str(error)[:160]})
                        return
                    self._json(200, {"ok": True, "state": payload})
                    return
                if path == "/api/commands":
                    self._json(200, {"ok": True, "pending": panel.queue.list_pending()})
                    return
                if path == "/api/health":
                    self._json(200, {"ok": True})
                    return
                self._json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                if path != "/api/commands":
                    self._json(404, {"ok": False, "error": "not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0 or length > 65536:
                    self._json(413, {"ok": False, "error": "body empty or too large"})
                    return
                try:
                    data = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("命令体需要 JSON 对象")
                    cmd = str(data.get("cmd") or "")
                    params = data.get("params") if isinstance(data.get("params"), dict) else {}
                    path_out = panel.queue.submit(cmd, params, cmd_id=data.get("id"))
                    self._json(201, {"ok": True, "id": path_out.stem})
                except Exception as error:  # noqa: BLE001
                    self._json(400, {"ok": False, "error": str(error)[:160]})

            def _read_only(self) -> None:
                self._json(405, {"ok": False, "error": "read-only panel"})

            do_PUT = _read_only
            do_DELETE = _read_only
            do_PATCH = _read_only

        self._httpd = ThreadingHTTPServer((self.host, self._port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        self._thread = None
