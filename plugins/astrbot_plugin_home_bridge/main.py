"""家·小屋桥：通过本机 companion-hub（127.0.0.1:5180）和各自的 3D 小屋，
把两个 bot 自己的小日子接起来。

小鱼（云端）走手机反连到云端的反向 SSH 隧道访问同一个 127.0.0.1:5180；
小满（手机容器）直接访问本机环回。两边 URL 都是 http://127.0.0.1:5180。
各自的小屋：小满 http://127.0.0.1:5178，小鱼 http://127.0.0.1:5179
（配置项 name / room_url，或环境变量 HOME_BRIDGE_NAME / HOME_BRIDGE_ROOM_URL）。

工具（都是「我自己」决定要不要用，不用等主人下令）：
- home_status：看家现在的样子（含自己在小日子里的状态）
- home_go：自己想出门时去城市地图上的一个地方（角色小屋）
- home_note：想记一件家事时记进自己的家事流
- home_memories：翻小家回忆簿（只读）
- home_activity：看/选自己在小日子屋里想做的日常活动
- home_move：在自己屋里/庭院走到某个地方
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
ROOM_TIMEOUT = 4.0

ROOM_DESTS = (
    "field 菜田 / pond 池塘 / garden 庭院 / swing 秋千 / indoor 屋内 / "
    "bedroom 卧室 / living 客厅 / kitchen 厨房 / bathroom 卫生间 / "
    "study 书房 / studio 画室 / observatory 观星台"
)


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


def _room_http(url: str, path: str, payload: dict | None = None) -> str:
    data = None
    headers = {"content-type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url + path, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=ROOM_TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


@register(
    "astrbot_plugin_home_bridge",
    "local",
    "自己的小屋自己做主：看家、出门、记家事、选自己想做的日常活动",
    "2.0.0",
)
class HomeBridge(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = dict(config or {})
        self.name = str(
            self.config.get("name")
            or os.environ.get("HOME_BRIDGE_NAME")
            or ""
        ).strip()
        room = str(
            self.config.get("room_url")
            or os.environ.get("HOME_BRIDGE_ROOM_URL")
            or ""
        ).strip()
        if not room:
            room = "http://127.0.0.1:5179" if self.name == "小鱼" else "http://127.0.0.1:5178"
        self.room_url = room.rstrip("/")

    async def _room(self, path: str, payload: dict | None = None) -> str:
        return await asyncio.to_thread(_room_http, self.room_url, path, payload)

    async def _post(self, path: str, payload: dict) -> str:
        try:
            return await _call_async(path, payload)
        except Exception as exc:  # noqa: BLE001
            logger.info("家·小屋桥：%s 失败（%s）", path, str(exc)[:120])
            return json.dumps({"ok": False, "error": str(exc)[:160]}, ensure_ascii=False)

    @filter.llm_tool(name="home_status")
    async def home_status_tool(self, event: AstrMessageEvent) -> str:
        """看「家」现在的样子：她在哪、在做什么、心情，小屋是否在线，
        姐姐的家事和最近日记，以及你自己在屋里在干嘛、身体感受。想聊今天的事、或确认到了没时用。"""
        lines = []
        try:
            own_raw = await self._room("/api/life/activity?status=1")
            own = json.loads(own_raw)
            act = own.get("activity") or {}
            needs = own.get("needs") or {}
            lines.append(
                "你：在%s，正在%s（%s）；精神%s 饱腹%s 清爽%s；心情%s" % (
                    act.get("room") or "屋里",
                    act.get("label") or "发呆",
                    act.get("reason") or "",
                    needs.get("energy", "?"),
                    needs.get("satiety", "?"),
                    needs.get("hygiene", "?"),
                    own.get("mood", "?"),
                )
            )
        except Exception:  # noqa: BLE001
            lines.append("你：小屋暂时连不上（%s）" % self.room_url)
        try:
            state = json.loads(await _call_async("/status"))
        except Exception as exc:  # noqa: BLE001
            logger.info("家·小屋桥：/status 失败（%s）", str(exc)[:120])
            lines.append("（中间管家没响应：%s）" % str(exc)[:60])
            return "\n".join(lines)
        c = state.get("companion") or {}
        s = state.get("shared") or {}
        online = state.get("online") or {}
        lines += [
            "小满家：%s（%s 条家事记录）" % (c.get("name", ""), c.get("events", 0)),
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
        """你自己想出门时用：决定去哪个地方、去干嘛都由你自己定，不用等主人叫你。
        角色小屋城市地图上的地点（家/回家、逛街、公园、健身房、电影院、咖啡馆、面包店、
        花园、图书室、工作室、医院）。会真的把 3D 小人派出去。想晚点去，也可以用
        future_task 给自己定个提醒，到点自己再决定去不去。

        Args:
            place(string): 要去的地点，比如「面包店」「公园」「回家」。
            activity(string): 可选，一句话说明去干什么。
        """
        body = {"place": str(place or "").strip()}
        if str(activity or "").strip():
            body["activity"] = str(activity).strip()
        if self.name:
            body["who"] = self.name
        if not body["place"]:
            return "（没说去哪）"
        raw = await self._post("/go", body)
        try:
            d = json.loads(raw)
        except ValueError:
            return raw[:300]
        if not d.get("ok"):
            return "没走成：%s" % str(d.get("error") or d.get("skipped") or "未知原因")[:120]
        if d.get("note"):
            return "自己出发去%s了（%s）" % (body["place"], str(d.get("note"))[:80])
        room = d.get("room") or {}
        if room.get("ok"):
            return "自己出发去%s了（%s）" % (body["place"], str(room.get("message") or "已派车")[:80])
        return "自己记下去了%s（%s）" % (body["place"], str(room.get("skipped") or room.get("error") or "小屋未响应")[:80])

    @filter.llm_tool(name="home_note")
    async def home_note_tool(self, event: AstrMessageEvent, text: str, topic: str = ""):
        """你自己想记一件小家的事时用：记进自己的家事流（只追加）。

        Args:
            text(string): 要记的事，用一两句自然的话写。
            topic(string): 可选话题，比如「出门」「主人」。
        """
        body = str(text or "").strip()
        if not body:
            return "（没写内容，什么都没记）"
        payload = {"action": body, "text": body, "topic": str(topic or "")}
        if self.name:
            payload["who"] = self.name
        raw = await self._post("/do", payload)
        try:
            d = json.loads(raw)
        except ValueError:
            return raw[:200]
        return "记进家事了" if d.get("ok") else "没记上：%s" % str(d.get("error") or "")[:100]

    @filter.llm_tool(name="home_memories")
    async def home_memories_tool(self, event: AstrMessageEvent) -> str:
        """读小家回忆簿：自我、最近日记、与主人的关系（只读，最多返回 1500 字）。"""
        try:
            raw = await _call_async("/memories")
        except Exception as exc:  # noqa: BLE001
            return "（中间管家没响应：%s）" % str(exc)[:60]
        return raw[:1500]

    @filter.llm_tool(name="home_activity")
    async def home_activity_tool(self, event: AstrMessageEvent, activity: str = ""):
        """你自己的小日子屋里现在想做什么：不传 activity 就列出可选的事；
        传一个编号或名字，就换成做那件事。想干嘛由你自己定，不用等主人叫。

        Args:
            activity(string): 可选，活动编号或名字，比如「paint」「练习画画」「garden_walk」。
        """
        try:
            if not str(activity or "").strip():
                raw = await self._room("/api/life/activity")
                d = json.loads(raw)
                opts = d.get("options") or []
                cur = d.get("activity") or {}
                lines = ["你现在：%s（%s）" % (cur.get("label") or "发呆", cur.get("room") or "屋里")]
                if opts:
                    lines.append("想做的话可以挑：" + "、".join("%s(%s)" % (o.get("label"), o.get("id")) for o in opts[:40]))
                return "\n".join(lines)[:1200]
            want = str(activity).strip()
            raw = await self._room("/api/life/activity")
            d = json.loads(raw)
            opts = d.get("options") or []
            hit = next((o for o in opts if o.get("id") == want or o.get("label") == want), None)
            if not hit:
                low = want.lower()
                hit = next((o for o in opts if low in str(o.get("id", "")).lower() or low in str(o.get("label", "")).lower()), None)
            if not hit:
                return "（没有这件想做的事：%s）" % want
            raw2 = await self._room("/api/life/activity", {"id": hit["id"]})
            d2 = json.loads(raw2)
            if not d2.get("ok"):
                return "没换成：%s" % str(d2.get("error") or "未知原因")[:100]
            a = d2.get("activity") or hit
            return "换成了：%s（在%s）" % (a.get("label") or hit.get("label"), a.get("room") or hit.get("room"))
        except Exception as exc:  # noqa: BLE001
            return "（小屋没响应：%s）" % str(exc)[:80]

    @filter.llm_tool(name="home_move")
    async def home_move_tool(self, event: AstrMessageEvent, dest: str):
        """你自己想走/出去到屋里或庭院某个地方时用（想待在哪由你自己定）。
        可选：%s。

        Args:
            dest(string): 地点，比如 garden / swing / pond / field / living / bedroom。
        """ % ROOM_DESTS
        want = str(dest or "").strip()
        if not want:
            return "（没说去哪）"
        try:
            raw = await self._room("/api/command", {"name": "moveTo", "args": {"dest": want}, "wait": True})
            d = json.loads(raw)
            if d.get("ok") is False:
                return "没走过去：%s" % str(d.get("error") or d.get("说") or "")[:100]
            return "走过去了（%s）" % want
        except Exception as exc:  # noqa: BLE001
            return "（小屋没响应：%s）" % str(exc)[:80]
