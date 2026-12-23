from __future__ import annotations

"""小满泡泡版运维通道（仅本机，路径固定）。

作用：
1) 命令通道：每 5 秒看 /sdcard/Download/DSH-Go/xiaoman-op/cmd.sh；存在就执行并把
   stdout/stderr/rc 写到同目录 out.log。宿主（/root）可直接读写 /sdcard，因此不用手打终端。
2) 镜像通道：/sdcard/Download/DSH-Go/xiaoman-op/mirror.on 存在时，每 10 分钟把
   memory.db / data_v4.db 做一致性快照 + her_home / workspace / 小状态 JSON 复制到
   /sdcard/Download/DSH-Go/xiaoman-mirror/，供宿主侧 cron 脚本继续读。
3) 心跳：每轮写 heartbeat.json，宿主据此判断插件活着。

不做网络访问、不做消息处理；只跑固定路径的脚本。
"""

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.star import Context, Star, register

SD = Path("/sdcard/Download/DSH-Go/xiaoman-op")
MIRROR = Path("/sdcard/Download/DSH-Go/xiaoman-mirror")
DATA = Path("/root/AstrBot/data")
LM = DATA / "plugin_data" / "astrbot_plugin_long_memory_agent"
HER_HOME = LM / "her_home" / "小满"

PLUGIN_VERSION = "1.0.0"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str) -> None:
    try:
        logger.info("[xiaoman_op] %s", msg)
    except Exception:
        pass
    try:
        SD.mkdir(parents=True, exist_ok=True)
        with (SD / "agent.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{_now()}] {msg}\n")
    except Exception:
        pass


def _write_json(path: Path, payload) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _sqlite_snapshot(src: Path, dst: Path) -> None:
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    so = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    do = sqlite3.connect(tmp)
    with do:
        so.backup(do)
    do.close()
    so.close()
    os.replace(tmp, dst)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class _CommandRunner:
    """轮询固定脚本路径并执行。"""

    def __init__(self) -> None:
        self._thread = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="xiaoman-op-cmd", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                _log(f"命令轮询异常：{exc!r}")
            time.sleep(5)

    def _tick(self) -> None:
        SD.mkdir(parents=True, exist_ok=True)
        cmd = SD / "cmd.sh"
        if not cmd.exists():
            return
        started = time.time()
        running = SD / f"running-{int(started)}.sh"
        os.replace(cmd, running)
        _log(f"开始执行 {running.name}")
        rc = 1
        stdout = ""
        stderr = ""
        try:
            proc = subprocess.run(
                ["bash", str(running)],
                capture_output=True,
                text=True,
                timeout=900,
            )
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc = 124
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = "TIMEOUT(900s)"
        except Exception as exc:  # noqa: BLE001
            stderr = repr(exc)
        dur = time.time() - started
        try:
            with (SD / "out.log").open("w", encoding="utf-8") as fh:
                fh.write(f"# {_now()} rc={rc} dur={dur:.1f}s script={running.name}\n")
                fh.write("--- stdout ---\n")
                fh.write(stdout or "")
                fh.write("\n--- stderr ---\n")
                fh.write(stderr or "")
                fh.write("\n")
        except Exception as exc:  # noqa: BLE001
            _log(f"写 out.log 失败：{exc!r}")
        with (SD / "history.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{_now()}] rc={rc} dur={dur:.1f}s {running.name}\n")
        try:
            running.unlink()
        except OSError:
            pass
        _log(f"执行完成 rc={rc} dur={dur:.1f}s")


def _mirror_once() -> dict:
    """把运行数据镜像到 /sdcard（宿主侧 cron 读）。用文件时间戳自限速，防止插件重载后多线程重复镜像。"""
    MIRROR.mkdir(parents=True, exist_ok=True)
    marker = MIRROR / ".last_mirror"
    now_ts = time.time()
    try:
        last = float(marker.read_text(encoding="utf-8").strip() or 0)
    except Exception:
        last = 0.0
    if now_ts - last < 580:
        return {"skipped": True, "age": now_ts - last}
    marker.write_text(str(now_ts), encoding="utf-8")

    manifest = {"at": _now(), "items": {}}

    for src, name in ((LM / "memory.db", "memory.db"), (DATA / "data_v4.db", "data_v4.db")):
        if not src.exists():
            continue
        dst = MIRROR / name
        _sqlite_snapshot(src, dst)
        manifest["items"][name] = {"size": dst.stat().st_size, "sha256": _sha256(dst)}

    if HER_HOME.exists():
        dst = MIRROR / "her_home"
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(HER_HOME, dst)

    ws = LM / "workspace"
    if ws.exists():
        dst = MIRROR / "workspace"
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("voice_profile.json",):
            src = ws / name
            if src.exists():
                shutil.copy2(src, dst / name)
        snaps = sorted(ws.glob("persona_snapshot_*.md"))
        if snaps:
            shutil.copy2(snaps[-1], dst / snaps[-1].name)

    state_dir = MIRROR / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    for name in (
        "affect.json", "mood.json", "life_state.json", "sleep_state.json",
        "coined.json", "scheduled_tasks.json",
    ):
        src = LM / name
        if src.exists():
            shutil.copy2(src, state_dir / name)

    # 插件运行时状态（night-watch 需要 review_gate_state.json）
    rg = DATA / "plugins" / "astrbot_plugin_long_memory_agent" / "review_gate_state.json"
    if rg.exists():
        try:
            shutil.copy2(rg, MIRROR / "review_gate_state.json")
        except OSError as exc:
            _log(f"复制 review_gate_state 失败：{exc!r}")

    _write_json(MIRROR / "manifest.json", manifest)
    return manifest


def _mirror_loop() -> None:
    last_mirror = 0.0
    while True:
        try:
            on = (SD / "mirror.on").exists()
            heartbeat = {
                "at": _now(),
                "plugin": "astrbot_plugin_xiaoman_op",
                "version": PLUGIN_VERSION,
                "mirror_on": on,
                "pid": os.getpid(),
                "last_mirror": last_mirror,
            }
            _write_json(SD / "heartbeat.json", heartbeat)
            # 60 秒轮询开关；是否真镜像由 _mirror_once 里的文件时间戳控制（最多 10 分钟一次）
            if on:
                result = _mirror_once()
                if result.get("skipped"):
                    last_mirror = last_mirror
                else:
                    last_mirror = time.time()
                    _log("镜像已更新")
        except Exception as exc:  # noqa: BLE001
            _log(f"镜像异常：{exc!r}")
        time.sleep(60)


@register(
    "astrbot_plugin_xiaoman_op",
    "local",
    "小满迁移/运维命令通道 + 数据镜像（仅本机，固定 /sdcard 路径）",
    PLUGIN_VERSION,
)
class XiaomanOpPlugin(Star):
    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self._runner = _CommandRunner()
        self._mirror_thread = None

    async def initialize(self) -> None:
        SD.mkdir(parents=True, exist_ok=True)
        _log(f"插件已加载 version={PLUGIN_VERSION} data={DATA}")
        self._runner.start()
        if not self._mirror_thread:
            self._mirror_thread = threading.Thread(
                target=_mirror_loop, name="xiaoman-op-mirror", daemon=True
            )
            self._mirror_thread.start()
        await asyncio.sleep(0)
