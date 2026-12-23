# -*- coding: utf-8 -*-
"""bili_browse：B站浏览（热门 / 搜索 / 视频详情）。

给自主动作循环用——它在白名单里只能调 extension_call，
所以把 B 站能力做成这里的一个工具，她就能自己去看了。

只用公开接口 + 本机已登录的 SESSDATA（有就用，没有也能搜）。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
CK_PATH = "/home/ubuntu/AstrBot/data/config/astrbot_plugin_denia_share_config.json"


def _cookie() -> str:
    try:
        import re
        raw = open(CK_PATH, encoding="utf-8-sig").read()
        m = re.search(r"SESSDATA=([^\"\\s,}]+)", raw)
        return "SESSDATA=" + m.group(1) if m else ""
    except Exception:
        return ""


def _get(url: str) -> dict:
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    ck = _cookie()
    if ck:
        headers["Cookie"] = ck
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _fmt(items: list, limit: int) -> str:
    lines = []
    for i, v in enumerate(items[:limit], 1):
        stat = v.get("stat") or {}
        play = stat.get("view") or v.get("play") or 0
        title = str(v.get("title") or "").strip()
        owner = (v.get("owner") or {}).get("name") or v.get("author") or ""
        bvid = v.get("bvid") or ""
        dur = v.get("duration") or ""
        lines.append(f"{i}. {title}｜UP主 {owner}｜播放 {play}｜{dur}｜"
                     f"https://bilibili.com/video/{bvid}")
    return "\n".join(lines)


async def call_tool(api, name: str, params: dict) -> str:
    params = params if isinstance(params, dict) else {}
    try:
        if name == "popular":
            n = int(params.get("limit") or 8)
            js = _get("https://api.bilibili.com/x/web-interface/popular?ps=20&pn=1")
            items = (js.get("data") or {}).get("list") or []
            if not items:
                return json.dumps({"ok": False, "error": f"没拿到热门数据：{js.get('code')}"},
                                  ensure_ascii=False)
            return json.dumps({"ok": True, "text": _fmt(items, n),
                               "hint": "挑一两个你真觉得有意思的说出来，别提接口"},
                              ensure_ascii=False)

        if name == "search":
            kw = str(params.get("keyword") or "").strip() or "知识"
            n = int(params.get("limit") or 8)
            url = ("https://api.bilibili.com/x/web-interface/search/type?search_type=video"
                   "&keyword=" + urllib.parse.quote(kw))
            js = _get(url)
            items = (js.get("data") or {}).get("result") or []
            if not items:
                return json.dumps({"ok": False,
                                   "error": f"搜「{kw}」没结果（code={js.get('code')}，可能风控）"},
                                  ensure_ascii=False)
            return json.dumps({"ok": True, "text": _fmt(items, n),
                               "hint": "挑一两个有意思的说出来，别提接口"},
                              ensure_ascii=False)

        if name == "detail":
            bvid = str(params.get("bvid") or "").strip()
            if not bvid:
                return json.dumps({"ok": False, "error": "要给 bvid"}, ensure_ascii=False)
            js = _get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
            d = js.get("data") or {}
            desc = str(d.get("desc") or "")[:400]
            return json.dumps({"ok": True,
                               "text": f"{d.get('title')}\n简介：{desc}",
                               "hint": "看完把学到的点说出来，别提接口"},
                              ensure_ascii=False)

        return f"bili_browse 没有叫 {name} 的工具（可用：popular / search / detail）"
    except Exception as e:
        return json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"},
                          ensure_ascii=False)
