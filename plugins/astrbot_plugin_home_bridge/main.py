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
from urllib.parse import quote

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

    @staticmethod
    def _norm_who(text: str) -> str:
        s = str(text or "").strip().lower()
        if "小鱼" in s or "姐姐" in s or "如絮" in s or "xiaoyu" in s:
            return "小鱼"
        if "小满" in s or "妹妹" in s or "嫣然" in s or "xiaoman" in s:
            return "小满"
        return str(text or "").strip()

    async def initialize(self) -> None:
        """后台看着自己门口：有人敲门就按自己的性格决定开不开。"""
        self._stop = asyncio.Event()
        self._door_task = None
        if self.name in ("小满", "小鱼"):
            self._door_task = asyncio.create_task(self._door_loop())
            logger.info("家·小屋桥：%s 的门口开始听着了", self.name)

    async def terminate(self) -> None:
        stop = getattr(self, "_stop", None)
        if stop is not None:
            stop.set()
        task = getattr(self, "_door_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except Exception:  # noqa: BLE001
                pass

    async def _door_loop(self) -> None:
        while True:
            stop = getattr(self, "_stop", None)
            if stop is not None and stop.is_set():
                return
            try:
                await self._check_door()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.info("家·小屋桥：看门口失败（%s）", str(exc)[:120])
            await asyncio.sleep(6)

    async def _check_door(self) -> None:
        who = self.name
        if who not in ("小满", "小鱼"):
            return
        raw = await _call_async("/visit/inbox?who=" + quote(who))
        d = json.loads(raw)
        knock = d.get("knock") or {}
        if not knock:
            return
        guest = str(knock.get("from") or "")
        note = str(knock.get("note") or "")
        system_prompt = ""
        try:
            st = json.loads(await _call_async("/status"))
            comp = st.get("companion") or {}
            if who == comp.get("name"):
                narr = str(comp.get("narrative") or "")
            else:
                narr = ""
                for s in st.get("sisters") or []:
                    if s.get("name") == who:
                        narr = str(s.get("narrative") or "")
                        break
            if narr:
                system_prompt = "你是%s。%s\n" % (who, narr[:1200])
        except Exception:  # noqa: BLE001
            pass
        if not system_prompt:
            try:
                persona = await self.context.persona_manager.get_default_persona_v3(None)
                system_prompt = str(persona.get("prompt") or "")[:1500]
            except Exception:  # noqa: BLE001
                system_prompt = ""
        system_prompt += (
            "\n\n现在%s在你家门口敲门。你就是%s，按自己的心情和性格决定开不开门，"
            "不用当客服，也不用问主人。只回一行：先写「开门」或「不开门」，后面可接一句不超过20字的话。" % (guest, who)
        )
        prompt = "门口是%s，说：「%s」。你自己决定开不开门。" % (guest, note or "我在门口，想来找你")
        try:
            prov = self.context.get_using_provider()
            if prov is None:
                prov = await self.context.get_using_provider_async()
            if prov is None:
                raise RuntimeError("没拿到聊天模型")
            resp = await prov.text_chat(prompt=prompt, system_prompt=system_prompt)
            text = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.info("家·小屋桥：%s 决定开不开门时出错（%s）", who, str(exc)[:120])
            return
        if not text:
            return
        head = text[:30]
        no_words = ("不开", "不进来", "别来", "拒绝", "不方便", "下次", "不行", "不想", "不要")
        yes_words = ("开门", "进来", "来吧", "好呀", "好啊", "可以", "行", "嗯")
        accept = any(w in head for w in yes_words) and not any(w in head for w in no_words)
        said = text
        for w in ("开门", "不开门"):
            said = said.replace(w, "", 1)
        said = said.strip(" ：:，,。.!！\n\t")[:40]
        payload = {"who": who, "accept": accept, "note": said}
        ans_raw = await _call_async("/visit/answer", payload)
        try:
            ans = json.loads(ans_raw)
        except ValueError:
            ans = {}
        logger.info("家·小屋桥：%s 对%s的敲门：%s（%s）", who, guest, "开门" if accept else "不开门", (ans.get("error") or said)[:60])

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
        if self.name in ("小满", "小鱼"):
            try:
                vr = json.loads(await _call_async("/visit/status?who=" + quote(self.name)))
                if vr.get("active"):
                    a = vr["active"]
                    if vr.get("role") == "host":
                        lines.append("串门：%s正在我家串门（还剩%d分钟）" % (a.get("guest"), (vr.get("remaining") or 0) // 60))
                    elif vr.get("role") == "guest":
                        lines.append("串门：我正在%s家串门（还剩%d分钟）" % (a.get("host"), (vr.get("remaining") or 0) // 60))
                elif vr.get("pending"):
                    p = vr["pending"]
                    if vr.get("pending_for_me"):
                        lines.append("串门：%s在门口敲门（%s），想开门就自己决定" % (p.get("from"), p.get("note") or ""))
                    elif vr.get("i_am_knocking"):
                        lines.append("串门：我在%s家门口等开门" % p.get("to"))
            except Exception:  # noqa: BLE001
                pass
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

    @filter.llm_tool(name="home_visit")
    async def home_visit_tool(self, event: AstrMessageEvent, to: str, note: str = ""):
        """你自己想串门时用：去对方家敲门，等对方自己决定开不开门。
        对方开门后你会进她家待一会儿（约12分钟，到点自己回来），回不来就等她开。

        Args:
            to(string): 去谁家：小鱼或小满。
            note(string): 可选，敲门时说的一句话，比如「姐姐我来啦，一起玩吗」。
        """
        target = self._norm_who(to)
        me = self._norm_who(self.name) if self.name else ""
        if me not in ("小满", "小鱼"):
            return "（还没配好我是谁，先不能串门）"
        if target == me:
            return "（那就是你自己家）"
        raw = await self._post("/visit/knock", {"from": me, "to": target, "note": str(note or "")[:200]})
        try:
            d = json.loads(raw)
        except ValueError:
            return raw[:200]
        if not d.get("ok"):
            return "敲不成：%s" % str(d.get("error") or "")[:100]
        if d.get("pending", {}).get("note") and target:
            return "敲了%s家的门，在门口等她自己决定开不开（我说：%s）" % (target, str(note or "")[:40])
        return "敲了%s家的门，在门口等她开门" % target

    @filter.llm_tool(name="home_door")
    async def home_door_tool(self, event: AstrMessageEvent, action: str = "看", note: str = ""):
        """你自己门口和串门的事：看门口有没有人/串门到哪了，或自己决定开门、不开门、回家。

        Args:
            action(string): 看 / 开门 / 不开门 / 回家（也可以写 look/open/decline/leave）。
            note(string): 可选，开门或不开门时想回对方的一句话。
        """
        act = str(action or "看").strip().lower()
        me = self._norm_who(self.name) if self.name else ""
        if me not in ("小满", "小鱼"):
            return "（还没配好我是谁）"
        if act in ("看", "look", "status", ""):
            try:
                d = json.loads(await _call_async("/visit/status?who=" + quote(me)))
            except Exception as exc:  # noqa: BLE001
                return "（中间管家没响应：%s）" % str(exc)[:60]
            if d.get("active"):
                a = d["active"]
                if d.get("role") == "host":
                    return "%s正在我家串门，还剩%d分钟" % (a.get("guest"), (d.get("remaining") or 0) // 60)
                if d.get("role") == "guest":
                    return "我正在%s家串门，还剩%d分钟" % (a.get("host"), (d.get("remaining") or 0) // 60)
            if d.get("pending") and d.get("pending_for_me"):
                p = d["pending"]
                return "%s在门口敲门：%s" % (p.get("from"), p.get("note") or "（没说话）")
            if d.get("pending") and d.get("i_am_knocking"):
                return "我在%s家门口等开门" % d["pending"].get("to")
            return "门口没人，也没在串门"
        if act in ("开门", "open", "accept", "进"):
            raw = await self._post("/visit/answer", {"who": me, "accept": True, "note": str(note or "")[:200]})
            try:
                d = json.loads(raw)
            except ValueError:
                return raw[:200]
            if not d.get("ok"):
                return "开不了：%s" % str(d.get("error") or "")[:100]
            return "开了门，让%s进来了（我说：%s）" % ((d.get("active") or {}).get("guest", ""), str(note or "")[:40])
        if act in ("不开门", "不开", "decline", "拒绝"):
            raw = await self._post("/visit/answer", {"who": me, "accept": False, "note": str(note or "")[:200]})
            try:
                d = json.loads(raw)
            except ValueError:
                return raw[:200]
            if not d.get("ok"):
                return "回不了：%s" % str(d.get("error") or "")[:100]
            return "没开门，回了一句：%s" % (str(note or "")[:40] or "现在不方便")
        if act in ("回家", "走", "回去", "leave", "go"):
            raw = await self._post("/visit/leave", {"who": me})
            try:
                d = json.loads(raw)
            except ValueError:
                return raw[:200]
            if not d.get("ok"):
                return "回不了：%s" % str(d.get("error") or "")[:100]
            return "回自己家了"
        return "（不认识这个动作：%s）" % act
