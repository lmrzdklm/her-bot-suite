import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"
sys.path.insert(0, str(PLUGINS))

try:
    from astrbot.api import logger  # noqa: F401
except Exception:  # 无 AstrBot 环境时用最小桩
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        warning = debug = info

    api.logger = _Logger()
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api

from astrbot_plugin_long_memory_agent.src.sticker_qq import (  # noqa: E402
    collect_items,
    existing_count,
    load_index,
    local_sticker_files,
    parse_favorite_details,
    plan_prune,
    save_index_atomic,
    send_sticker_record,
    upload_candidates,
)
from astrbot_plugin_long_memory_agent.src.stickers import StickerManager  # noqa: E402

MIGRATE = PLUGINS / "astrbot_plugin_long_memory_agent" / "scripts" / "sticker_qq_migrate.py"
SHA = "a" * 64
MD5 = "ABC123"


def _write_index(root: Path, index: dict) -> None:
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


class FakeGateway:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []

    async def execute(self, action, **params):
        self.calls.append((action, params))
        if self.fail:
            raise RuntimeError("upstream failed")
        return {"status": "ok", "retcode": 0}


class StickerIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_qq_only_entry_is_still_listed_and_resolved(self):
        _write_index(self.root, {
            SHA: {
                "summary": "开心", "description": "一只开心的猫", "uses": 5,
                "last_seen": "2026-12-24T12:00:00+08:00",
                "qq_md5": MD5, "qq_res_id": "res-1", "qq_url": "http://example/x.gif",
            }
        })
        manager = StickerManager(self.root)
        entries = manager.catalog(limit=10)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["sticker_id"], SHA)
        self.assertEqual(entries[0]["qq_md5"], MD5)
        record = manager.resolve("aaaa")
        self.assertIsNotNone(record)
        self.assertEqual(record.sha256, SHA)
        self.assertEqual(record.qq_md5, MD5)
        self.assertEqual(record.qq_res_id, "res-1")
        self.assertEqual(record.path, "")
        self.assertEqual(manager.stats().count, 1)
        self.assertEqual(manager.stats().total_bytes, 0)

    def test_resolve_ref_returns_qq_fields(self):
        _write_index(self.root, {
            SHA: {"summary": "开心", "description": "一只开心的猫", "uses": 5,
                  "last_seen": "2026-12-24T12:00:00+08:00", "qq_md5": MD5}
        })
        manager = StickerManager(self.root)
        record = manager.resolve_ref("开心")
        self.assertIsNotNone(record)
        self.assertEqual(record.qq_md5, MD5)
        self.assertTrue(manager.pick("开心"))

    def test_select_includes_qq_only_by_last_seen(self):
        old = "b" * 64
        _write_index(self.root, {
            SHA: {"uses": 1, "last_seen": "2026-12-01T08:00:00+08:00", "qq_md5": MD5},
            old: {"uses": 1, "last_seen": "2026-12-24T08:00:00+08:00", "qq_md5": "OLDMD5"},
        })
        manager = StickerManager(self.root)
        records = manager.select(limit=1)
        self.assertEqual(records[0].sha256, old)

    def test_legacy_local_file_without_index_still_listed(self):
        (self.root / f"{SHA}.png").write_bytes(b"data")
        manager = StickerManager(self.root)
        self.assertEqual([e["sticker_id"] for e in manager.catalog()], [SHA])
        self.assertIsNotNone(manager.resolve(SHA))
        self.assertEqual(manager.stats().count, 1)


class SendHelperTest(unittest.TestCase):
    def test_prefers_qq_favorite(self):
        gateway = FakeGateway()
        local_called = []
        noted = []

        async def send_local():
            local_called.append(True)

        async def note():
            noted.append(True)

        record = types.SimpleNamespace(qq_md5=MD5, path="/tmp/none", sha256=SHA)
        ok = asyncio.run(send_sticker_record(
            record, gateway=gateway, qq_enabled=True, group_id="12345",
            send_local=send_local, note_use=note))
        self.assertTrue(ok)
        self.assertEqual(gateway.calls, [("send_custom_face", {"emoji_id": MD5, "group_id": 12345})])
        self.assertFalse(local_called)
        self.assertEqual(len(noted), 1)

    def test_qq_failure_falls_back_to_local(self):
        gateway = FakeGateway(fail=True)
        local_called = []
        noted = []

        async def send_local():
            local_called.append(True)

        async def note():
            noted.append(True)

        record = types.SimpleNamespace(qq_md5=MD5, path="local.png", sha256=SHA)
        ok = asyncio.run(send_sticker_record(
            record, gateway=gateway, qq_enabled=True, user_id="999",
            send_local=send_local, note_use=note))
        self.assertTrue(ok)
        self.assertEqual(local_called, [True])
        self.assertEqual(len(noted), 1)

    def test_no_qq_no_local_is_silent_skip(self):
        gateway = FakeGateway()
        record = types.SimpleNamespace(qq_md5=None, path="", sha256=SHA)
        ok = asyncio.run(send_sticker_record(
            record, gateway=gateway, qq_enabled=True, group_id="12345"))
        self.assertFalse(ok)
        self.assertEqual(gateway.calls, [])

    def test_disabled_flag_does_not_call_send_custom_face(self):
        gateway = FakeGateway()
        local_called = []

        async def send_local():
            local_called.append(True)

        record = types.SimpleNamespace(qq_md5=MD5, path="local.png", sha256=SHA)
        ok = asyncio.run(send_sticker_record(
            record, gateway=gateway, qq_enabled=False, group_id="12345",
            send_local=send_local))
        self.assertTrue(ok)
        self.assertEqual(gateway.calls, [])
        self.assertEqual(local_called, [True])


class MigrationTest(unittest.TestCase):
    def test_floor_keeps_at_least_min_keep(self):
        index = {}
        files = {}
        for i in range(350):
            sid = f"{i:064x}"
            index[sid] = {"uses": i % 7, "qq_md5": f"M{i}", "qq_res_id": f"r{i}",
                          "last_seen": f"2026-12-{(i % 28) + 1:02d}T08:00:00+08:00"}
        self.assertEqual(existing_count(index, files), 350)
        removed = plan_prune(index, files, 300)
        self.assertEqual(len(removed), 50)
        self.assertEqual(existing_count(index, files) - len(removed), 300)

    def test_floor_never_below_min_keep_when_fewer_exist(self):
        index = {f"{i:064x}": {"uses": 0} for i in range(20)}
        files = {sid: Path(f"/tmp/{sid}.png") for sid in index}  # 不访问磁盘，仅计数
        # 这里 files 路径不存在也应算现存吗？local_sticker_files 才看磁盘；
        # collect_items 直接接收 files 映射，用来验证纯函数保底。
        self.assertEqual(len(plan_prune(index, files, 300)), 0)

    def test_upload_order_uses_desc_last_seen_desc(self):
        files = {}
        index = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sid, uses, seen in (("a" * 64, 1, "2026-12-01T08:00:00+08:00"),
                                    ("b" * 64, 9, "2026-12-01T08:00:00+08:00"),
                                    ("c" * 64, 9, "2026-12-24T08:00:00+08:00")):
                path = root / f"{sid}.png"
                path.write_bytes(b"x")
                files[sid] = path
                index[sid] = {"uses": uses, "last_seen": seen}
            ordered = [item["sticker_id"] for item in upload_candidates(index, files)]
            self.assertEqual(ordered, ["c" * 64, "b" * 64, "a" * 64])

    def test_dry_run_does_not_modify(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = {}
            for i in range(350):
                sid = f"{i:064x}"
                index[sid] = {"uses": i, "qq_md5": f"M{i}", "qq_res_id": f"r{i}",
                              "last_seen": f"2026-12-{(i % 28) + 1:02d}T08:00:00+08:00"}
            _write_index(root, index)
            before = (root / "index.json").read_text(encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(MIGRATE), "--dry-run", "--index-dir", str(root),
                 "--min-keep", "300"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("计划清理 50 张", proc.stdout)
            self.assertIn("清理后共 300 张", proc.stdout)
            self.assertEqual((root / "index.json").read_text(encoding="utf-8"), before)

    def test_parse_favorite_details(self):
        payload = {"status": "ok", "retcode": 0,
                   "data": [{"md5": "abc", "resId": "res-9", "url": "http://u"}]}
        self.assertEqual(parse_favorite_details(payload),
                         {"ABC": {"res_id": "res-9", "url": "http://u"}})


class IngestMigratedTest(unittest.TestCase):
    def test_ingest_existing_qq_sha_does_not_write_local_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"\x89PNG\r\n\x1a\n" + b"0" * 16
            sha = hashlib.sha256(data).hexdigest()
            _write_index(root, {sha: {
                "summary": "旧摘要", "uses": 2, "qq_md5": MD5,
                "qq_res_id": "res-1", "last_seen": "2026-12-01T08:00:00+08:00",
            }})
            manager = StickerManager(root)
            record = asyncio.run(manager.ingest(
                {"data": {"base64": __import__("base64").b64encode(data).decode()}},
                source_ref="msg-1", trusted_get_image=True,
                metadata={"summary": "新摘要"},
            ))
            self.assertEqual(record.sha256, sha)
            self.assertEqual(record.qq_md5, MD5)
            self.assertFalse(any(
                p.name != "index.json" for p in root.iterdir()))
            saved = json.loads((root / "index.json").read_text(encoding="utf-8"))[sha]
            self.assertEqual(saved["qq_md5"], MD5)
            self.assertEqual(saved["qq_res_id"], "res-1")
            self.assertEqual(saved["summary"], "新摘要")
            self.assertEqual(saved["uses"], 3)


if __name__ == "__main__":
    unittest.main()
