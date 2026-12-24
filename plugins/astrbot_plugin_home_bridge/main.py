"""家·小屋桥：通过本机 companion-hub（127.0.0.1:5180）把两个 bot 和 3D 小屋接起来。

小鱼（云端）走手机反连到云端的反向 SSH 隧道访问同一个 127.0.0.1:5180；
小满（手机容器）直接访问本机环回。两边 URL 都是 http://127.0.0.1:5180。

工具：
- home_status：看她在哪、在做什么、谁家在线、姐姐家事、最近日记
- home_go：让她去某个地点（角色小屋城市地图会真的派 3D 小人出发）
- home_note：把一件小家的事记进她的家事流
- home_memories：读小家回忆簿（只读）

权限：只在私聊或管理员（主人）面前可用。
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

HUB = os.environ.get("COMPANION_HUB_URL", "http://127.0.0.1:5180").rstrip("/")
TIMEOUT = 6.0


def _call(path: str, payload: dict | None = None) -> str:
    url = HUB + path
    data = None
    headers = {"content-type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def _call_async(path: str, payload: dict | None = None) -> asyncio.Future:
    return asyncio.to_thread(_call, path, payload)


@register(
    "astrbot_plugin_home_bridge",
    "local",
    "查家的状态、派她出门、记家事（经 companion-hub）",
    "1.0.0",
)
class HomeBridge(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = dict(config or {})

    @staticmethod
    def _allowed(event: AstrMessageEvent) -> bool:
        try:
            if not str(event.get_group_id() or ""):
                return True
            return bool(event.is_admin())
        except Exception:
            return False

    async def _post(self, path: str, payload: dict) -> str:
        try:
            return await _call_async(path, payload)
        except Exception as exc:  # noqa: BLE001
            logger.info("家·小屋桥：%s 失败（%s）", path, str(exc)[:120])
            return json.dumps({"ok": False, "error": str(exc)[:160]}, ensure_ascii=False)

    @filter.llm_tool(name="home_status")
    async def home_status_tool(self, event: AstrMessageEvent) -> str:
        """看「家」现在的样子：她在哪、在做什么、心情，鱼鱼窝/角色小屋是否在线，
        姐姐小鱼的家事和最近日记。想聊她今天在干嘛、或确认她到没到某个地方时用。"""
        if not self._allowed(event):
            return "（家里的事只在私聊或主人面前才说）"
        try:
            state = json.loads(await _call_async("/status"))
        except Exception as exc:  # noqa: BLE001
            logger.info("家·小屋桥：/status 失败（%s）", str(exc)[:120])
            return "（中间管家没响应：%s）" % str(exc)[:60]
        c = state.get("companion") or {}
        s = state.get("shared") or {}
        online = state.get("online") or {}
        lines = [
            "她：%s（%s 条家事记录）" % (c.get("name", ""), c.get("events", 0)),
            "位置：%s，正在：%s" % (s.get("location") or "未知", s.get("activity") or "无"),
            "在线：鱼鱼窝 %s、角色小屋 %s、Agent Home %s" % (
                "在线" if online.get("fish_home") else "离线",
                "在线" if online.get("companion_room") else "离线",
                "在线" if online.get("agent_home") else "离线",
            ),
        ]
        sisters = state.get("sisters") or []
        if sisters:
            lines.append("姐姐：")
            for x in sisters:
                if x.get("error"):
                    lines.append("- %s：镜像未同步（%s）" % (x.get("name", ""), x.get("error")))
                    continue
                dd = ""
                if x.get("recent_diary"):
                    dd = "；最近日记：" + str(x["recent_diary"][-1].get("text") or "")[:80]
                lines.append("- %s：%s 条家事%s" % (x.get("name", ""), x.get("events", 0), dd))
        diary = c.get("recent_diary") or []
        if diary:
            lines.append("最近日记：")
            for d in diary[-2:]:
                lines.append("- " + str(d.get("text") or "")[:120])
        return "\n".join(lines)

    @filter.llm_tool(name="home_go")
    async def home_go_tool(self, event: AstrMessageEvent, place: str, activity: str = ""):
        """让她去一个地方：小屋地图上的地点（家/回家、逛街、公园、健身房、电影院、
        咖啡馆、面包店、花园、图书室、工作室、医院）。会真的把 3D 小人派出去。

        Args:
            place(string): 要去的地点，比如「面包店」「公园」「回家」。
            activity(string): 可选，一句话说明去干什么。
        """
        if not self._allowed(event):
            return "（带她出门只在家里人说的时候才做）"
        body = {"place": str(place or "").strip()}
        if str(activity or "").strip():
            body["activity"] = str(activity).strip()
        if not body["place"]:
            return "（没说去哪）"
        raw = await self._post("/go", body)
        try:
            d = json.loads(raw)
        except ValueError:
            return raw[:300]
        if not d.get("ok"):
            return "没走成：%s" % str(d.get("error") or d.get("skipped") or "未知原因")[:120]
        room = d.get("room") or {}
        if room.get("ok"):
            return "已让她出发去%s（%s）" % (body["place"], str(room.get("message") or "已派车")[:80])
        return "已记下她去了%s（%s）" % (body["place"], str(room.get("skipped") or room.get("error") or "小屋未响应")[:80])

    @filter.llm_tool(name="home_note")
    async def home_note_tool(self, event: AstrMessageEvent, text: str, topic: str = ""):
        """把一件小家发生的事记进她的家事流（只追加；带 hub 去重编号）。

        Args:
            text(string): 要记的事，用一两句自然的话写。
            topic(string): 可选话题，比如「出门」「主人」。
        """
        if not self._allowed(event):
            return "（家事只在私聊或主人面前才记）"
        body = str(text or "").strip()
        if not body:
            return "（没写内容，什么都没记）"
        payload = {"action": body, "text": body, "topic": str(topic or "")}
        raw = await self._post("/do", payload)
        try:
            d = json.loads(raw)
        except ValueError:
            return raw[:200]
        return "记进家事了" if d.get("ok") else "没记上：%s" % str(d.get("error") or "")[:100]

    @filter.llm_tool(name="home_memories")
    async def home_memories_tool(self, event: AstrMessageEvent) -> str:
        """读小家回忆簿：她的自我、最近日记、与主人的关系（只读，最多返回 1500 字）。"""
        if not self._allowed(event):
            return "（回忆簿只在私聊或主人面前才翻）"
        try:
            raw = await _call_async("/memories")
        except Exception as exc:  # noqa: BLE001
            return "（中间管家没响应：%s）" % str(exc)[:60]
        return raw[:1500]
