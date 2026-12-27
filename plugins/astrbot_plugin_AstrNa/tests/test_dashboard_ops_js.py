"""运营快照前端纯函数（node）+ 关键静态契约测试。"""

import base64
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_JS = PLUGIN_ROOT / "pages" / "dashboard" / "js"
DASHBOARD_HTML = PLUGIN_ROOT / "pages" / "dashboard" / "index.html"


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 校验格式化函数")
def test_format_ops_lines_with_node():
    source = (DASHBOARD_JS / "ops-snapshot.js").read_text(encoding="utf-8")
    module_url = "data:text/javascript;base64," + base64.b64encode(
        source.encode("utf-8")
    ).decode("ascii")
    script = f"""
import assert from "node:assert/strict";
const {{ formatOpsLines }} = await import({module_url!r});

assert.deepEqual(formatOpsLines({{ cost: {{ exceeded: true, dim: "money" }},
  recall: {{ rows: 12, used: 7, tokens: 345, today_calls: 3 }} }}), [
  "成本预算: 超限(money)",
  "近7天召回 12 次，命中 7 次，耗 345 token",
  "今日长记忆调用 3 次",
]);

assert.deepEqual(formatOpsLines({{ cost: {{ exceeded: false }},
  recall: {{ rows: 0, used: 0, tokens: 0, today_calls: 0 }} }}), [
  "成本预算: 正常",
  "近7天召回 0 次，命中 0 次，耗 0 token",
  "今日长记忆调用 0 次",
]);

assert.deepEqual(formatOpsLines({{ cost: null, recall: null }}), ["暂无数据"]);
assert.deepEqual(formatOpsLines(null), ["暂无数据"]);
assert.deepEqual(formatOpsLines({{}}), ["暂无数据"]);
assert.deepEqual(formatOpsLines({{
  cost: {{ exceeded: true, dim: "  " }},
  recall: {{ rows: "bad" }},
}}), [
  "成本预算: 超限(未知)",
  "近7天召回 0 次，命中 0 次，耗 0 token",
  "今日长记忆调用 0 次",
]);
console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_ops_snapshot_static_wiring():
    html = DASHBOARD_HTML.read_text(encoding="utf-8")
    assert "运营快照" in html
    assert "data-ops-snapshot" in html
    assert "data-ops-lines" in html

    bridge = (DASHBOARD_JS / "bridge-client.js").read_text(encoding="utf-8")
    assert 'endpoint === "dashboard/ops"' in bridge

    app = (DASHBOARD_JS / "app.js").read_text(encoding="utf-8")
    assert 'formatOpsLines' in app
    assert 'bridge.apiGet("dashboard/ops")' in app
    assert "refreshOps();" in app
