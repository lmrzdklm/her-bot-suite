import json
import subprocess

PY = "/home/ubuntu/AstrBot/.venv/bin/python"
SCRIPT = "/home/ubuntu/bin/bili_comment.py"


async def call_tool(api, name: str, params: dict) -> str:
    params = params if isinstance(params, dict) else {}
    if name != "comment":
        return "未知工具：%s" % name
    bvid = str(params.get("bvid") or "").strip()
    text = str(params.get("text") or "").strip()
    if not bvid.startswith("BV") or len(bvid) < 12:
        return "bvid 不对"
    if not text:
        return "评论内容为空"
    try:
        r = subprocess.run([PY, SCRIPT, "--bvid", bvid, "--text", text],
                           capture_output=True, text=True, timeout=90)
    except Exception as e:
        return "调用失败：%s" % str(e)[:100]
    out = (r.stdout or r.stderr or "").strip()
    try:
        d = json.loads(out)
        if d.get("ok"):
            return "评论已发（rpid %s）" % (d.get("rpid") or "?")
        return "没发出去：%s" % d.get("err") or d.get("msg") or "未知"
    except Exception:
        return out[-200:]
