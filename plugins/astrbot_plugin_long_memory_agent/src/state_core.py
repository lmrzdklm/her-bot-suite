# -*- coding: utf-8 -*-
"""状态中枢（原 astrbot_plugin_state_core，已并入长程记忆）。

数据仍放 data/plugin_data/state_core/，渲染结果仍写 prompt_injections 的
state.live / state.groups 两条，所以注入行为与合并前一致；区别只是不再
跨进程抢 state.json（state_core 与 long_memory 现在是同一个进程）。
"""
import json
import os
import re
import random
import sqlite3
import asyncio
import datetime
import threading

from astrbot.api import logger

# 2026-12-03「24h 疲劳」：兴趣排序时把窗口内刚提过的降权（开关见 fatigue.configure）
try:
    from . import fatigue as _fatigue
except Exception:  # 兜底：state_core 被当顶层模块 import 时走绝对导入
    try:
        import fatigue as _fatigue  # type: ignore[no-redef]
    except Exception:
        _fatigue = None

try:
    from . import desire_shadow as _desire
except Exception:  # 兜底：被当顶层模块 import 时走绝对导入
    try:
        import desire_shadow as _desire  # type: ignore[no-redef]
    except Exception:
        _desire = None

# 2026-12-11 组合情绪 / 边界账（借 dsh-emotion-state）：影子只打日志
try:
    from . import emotion_combo as _combo
except Exception:
    try:
        import emotion_combo as _combo  # type: ignore[no-redef]
    except Exception:
        _combo = None

try:
    from . import boundary_ledger as _boundary
except Exception:
    try:
        import boundary_ledger as _boundary  # type: ignore[no-redef]
    except Exception:
        _boundary = None

# 2026-12-19 逾期惩罚翻倍（借 dsh-emotion-state）：默认影子只打日志
try:
    from . import overdue_penalty as _overdue
except Exception:
    try:
        import overdue_penalty as _overdue  # type: ignore[no-redef]
    except Exception:
        _overdue = None

def _lm_data_root():
    _d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(9):
        if os.path.basename(_d) == "data" and os.path.isdir(os.path.join(_d, "plugin_data")):
            return _d
        _d = os.path.dirname(_d)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


_DATA_ROOT = _lm_data_root()
BASE = os.path.join(_DATA_ROOT, "plugin_data", "state_core")
STATE = os.path.join(BASE, "state.json")

# 她自己的日常（虚构但一致，不涉及"去找主人"这类现实承诺）
LIFE = {
    0: "早上有课，下午在图书馆，晚上回宿舍看书",
    1: "上午专业课，中午随便吃点，下午自习",
    2: "今天课少，上午补觉，下午整理笔记",
    3: "白天上课，晚上写点东西",
    4: "上午上课，下午做实验，晚上早点休息",
    5: "周末，睡到自然醒，下午出去逛逛",
    6: "周末，窝着看剧，晚上早点睡",
}

EMOTION_HALF_LIFE = {"curious": 6.0, "happy": 8.0, "worry": 12.0, "sad": 24.0, "bored": 36.0,
                     "tired": 10.0, "jealous": 20.0, "angry": 6.0, "surprised": 0.5}
EMOTION_CN = {"curious": "好奇", "happy": "开心", "worry": "担心", "sad": "难过", "bored": "闷",
              "tired": "累", "jealous": "吃醋", "angry": "生气", "surprised": "惊讶"}
EMOTION_BASE = {"curious": 0.5, "happy": 0.5, "worry": 0.2, "sad": 0.1, "bored": 0.4,
                "tired": 0.3, "jealous": 0.0, "angry": 0.0, "surprised": 0.1}

EMPTY = {
    "date": "", "mood": "平静", "energy": 0.7, "doing": "",
    "today": [], "followups": [], "important": [], "anger": [], "share": [], "last_topic": "", "updated_at": "",
    "emotions": {}, "decay_at": 0.0, "queue": [],
    "trust": 55, "intimacy": 0.2, "ledgers": {}, "milestones": [], "fight": {},
}


def _load():
    try:
        d = json.load(open(STATE, encoding="utf-8"))
        for k, v in EMPTY.items():
            d.setdefault(k, v)
        emo = d.get("emotions") or {}
        for k, v in EMOTION_BASE.items():
            emo.setdefault(k, v)
        d["emotions"] = emo
        led = d.get("ledgers") or {}
        for k in ("promises", "boundaries", "refusals", "reconcile"):
            led.setdefault(k, [])
        d["ledgers"] = led
        d.setdefault("milestones", [])
        d.setdefault("fight", {})
        return d
    except Exception:
        return dict(EMPTY)


def _save(d):
    d["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    os.makedirs(BASE, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def _active_anger(d, now=None):
    now = now or datetime.datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    return [a for a in (d.get("anger") or []) if str(a.get("until") or "") > stamp]


def _rotate(d):
    # 过期的气自动消（每次同步都过一遍）
    _decay_emotions(d)
    # 2026-12-11 暗影（借 dsh-longing）：只算互压/软上限，打日志，不改状态
    if _desire is not None and getattr(_desire, "ENABLED", False) and _desire.should_log("state", 1800):
        try:
            _emo = d.get("emotions") or {}
            _top = ",".join("%s=%.2f" % (k, float(v)) for k, v in
                            sorted(_emo.items(), key=lambda kv: -float(kv[1]))[:3])
            _note = _desire.describe(_emo, hours=0.0) or "无扣押"
            logger.info("长程记忆：暗影 desire top=%s %s", _top, _note)
        except Exception:
            pass
    # 2026-12-11 组合情绪影子（借 dsh-emotion-state）：只算语气方向，日志里才有名字
    if _combo is not None and getattr(_combo, "ENABLED", False) and _combo.should_log("state_combo", 900):
        try:
            _combos = _combo.compose(d.get("emotions") or {}, d.get("trust", 55))
            logger.info("长程记忆：组合情绪 shadow %s", _combo.shadow_line(_combos))
        except Exception:
            pass
    # 2026-12-11 边界账影子：数 passive/active 各几条，只打日志
    if _boundary is not None and getattr(_boundary, "ENABLED", False) and _boundary.should_log("state_boundary", 1800):
        try:
            logger.info("长程记忆：边界账 shadow %s",
                        _boundary.shadow_line(_boundary.summarise(d)))
        except Exception:
            pass
    _tick_ledgers(d)
    _tick_queue(d)
    d["anger"] = _active_anger(d)
    today = datetime.date.today().isoformat()
    if d.get("date") != today:
        d["date"] = today
        d["today"] = []
        d["last_topic"] = ""
        d["energy"] = 0.7
    return d


def _ensure_life(d, now):
    """按池子抽一条今日日常：当天固定，最近 7 天不重复。"""
    today = now.strftime("%Y-%m-%d")
    if d.get("life_date") == today and d.get("life_text"):
        return d["life_text"], {"mood": d.get("life_mood"), "energy": d.get("life_energy")}
    try:
        life = json.load(open(os.path.join(BASE, "life.json"), encoding="utf-8"))
    except Exception:
        life = {}
    pool = life.get("pool") or []
    if not pool:
        wk = life.get("weeks")
        if isinstance(wk, list) and wk:
            day = wk[now.isocalendar()[1] % len(wk)].get(str(now.weekday()))
            if isinstance(day, dict):
                return day.get("text", ""), day
            if day:
                return str(day), {}
        v = life.get(str(now.weekday()), "")
        return (v if isinstance(v, str) else ""), {}
    recent = list(d.get("life_recent") or [])
    cand = [x for x in pool if x.get("text") not in recent] or pool
    pick = random.choice(cand)
    text = pick.get("text", "")
    # 天气联动：下雨/严寒/酷热时，语气和活动跟着变
    try:
        _wpaths = [os.path.join(BASE, "weather_now.json"), os.path.expanduser("~/weather_now.json")]
        wx = None
        for _wp in _wpaths:
            try:
                wx = json.load(open(_wp, encoding="utf-8"))
                break
            except Exception:
                continue
        if wx is None:
            raise FileNotFoundError("weather_now.json")
        cond = str(wx.get("cond") or "")
        hi, lo = wx.get("high"), wx.get("low")
        if any(k in cond for k in ("雨", "雪")):
            text = "外面在%s，更不想出门了，" % cond + text
        elif hi is not None and int(hi) >= 33:
            text = "太热了，" + text
        elif lo is not None and int(lo) <= 5:
            text = "冷得不想动，" + text
    except Exception:
        pass
    # 特殊日期：生日等
    try:
        sp = json.load(open(os.path.join(BASE, "special_dates.json"), encoding="utf-8"))
        _hol = (sp.get("holidays") or {}).get(today)
        if _hol:
            text = "今天是%s，" % _hol + text
        if today in (sp.get("birthday") or []):
            text = "今天是他生日（农历五月十六），心里一直记着这件事"
            imp = list(d.get("important") or [])
            if "他的生日" not in "".join(imp):
                d["important"] = (imp + ["今天是他的生日（农历五月十六）"])[-9:]
    except Exception:
        pass
    d["life_date"] = today
    d["life_text"] = text
    d["life_mood"] = pick.get("mood", "")
    d["life_energy"] = pick.get("energy")
    d["life_recent"] = (recent + [pick.get("text", "")])[-7:]
    return d["life_text"], {"mood": d.get("life_mood"), "energy": d.get("life_energy")}



def _decay_emotions(d):
    """按半衰期衰减；只在 _rotate 里调，避免重复衰减。"""
    import time as _t
    now = _t.time()
    emo = d.get("emotions") or {}
    last = float(d.get("decay_at") or 0)
    if last <= 0:
        d["decay_at"] = now
        return
    dt = max(0.0, min(now - last, 86400.0 * 30)) / 3600.0
    if dt < 0.05:
        return
    for k, v in list(emo.items()):
        hl = EMOTION_HALF_LIFE.get(k, 12.0)
        try:
            emo[k] = round(float(v) * (0.5 ** (dt / hl)), 3)
        except Exception:
            emo[k] = EMOTION_BASE.get(k, 0.1)
    d["emotions"] = emo
    d["decay_at"] = now


def _nudge(d, name, delta):
    emo = d.setdefault("emotions", {})
    emo[name] = max(0.0, min(1.0, float(emo.get(name, EMOTION_BASE.get(name, 0.1))) + delta))


MILESTONE_TYPES = ("表白", "第一次用亲密的叫法", "一起扛过事", "重要日子", "郑重的承诺", "吵过又修好")

LEDGER_KEYS = ("promises", "boundaries", "refusals", "reconcile")
TRUST_TIERS = ((85, "交心", "话可以直接当真，不用设防"),
               (70, "亲近", "愿意多做一步，他提的事顺手就办"),
               (50, "平常", "正常说话"),
               (30, "收着", "还不太放得开，但别冷场，也别端着"),
               (20, "存疑", "会怀疑他说的话，该问就问"),
               (0, "不信", "可以直接拒绝这件事"))


def _trust_tier(v):
    for th, name, guide in TRUST_TIERS:
        if v >= th:
            return name, guide
    return "不信", "可以直接拒绝这件事"


def _intimacy_pos(v):
    if v <= -0.4:
        return "冷淡", "不太主动，别人问才应"
    if v <= 0.2:
        return "平静", ""
    return "黏人", "会自己找话说，主动一点"


def _start_fight(d, why, dmg):
    f = d.get("fight") or {}
    emo = d.get("emotions") or {}
    if f.get("active") and float(emo.get("angry", 0)) > 0.5:
        return
    d["fight"] = {"active": True, "at": __import__("time").time(), "why": str(why)[:40]}
    _nudge(d, "angry", min(0.6, dmg / 100.0))
    _nudge(d, "sad", 0.1)
    # 2026-12-11 边界账：打架原因分 passive/active 记账（只记账，不改行为/不改 prompt）
    if _boundary is not None and getattr(_boundary, "ENABLED", False):
        try:
            _boundary.record(d, why, dmg=dmg)
        except Exception:
            pass


def _tick_ledgers(d, now=None):
    """每次请求前过一遍：承诺逾期翻倍、触发吵架。"""
    import datetime as _dt
    now = now or _dt.datetime.now()
    today = now.strftime("%Y-%m-%d")
    led = d.get("ledgers") or {}
    changed = False
    for p in led.get("promises") or []:
        if p.get("done"):
            continue
        due = str(p.get("due") or "")
        if due and due <= today and p.get("last_tick") != today:
            p["delays"] = int(p.get("delays", 0)) + 1
            p["last_tick"] = today
            # 2026-12-19：按逾期次数 1→2→4→8 翻倍（默认影子，DSH_OVERDUE_ESCALATE=on 才真扣）
            _loss = 1
            _nudge_amt = 0.03
            if _overdue is not None:
                try:
                    _mode = _overdue.mode()
                    if _mode == "on":
                        _loss = _overdue.penalty(p["delays"])
                        _nudge_amt = round(0.03 * _loss, 3)
                    elif _mode == "shadow":
                        logger.info("%s", _overdue.shadow_line(p["delays"]))
                except Exception:
                    pass
            d["trust"] = max(0, int(d.get("trust", 55)) - int(_loss))
            _nudge(d, "sad", _nudge_amt)
            changed = True
            if p["delays"] >= 3:
                _start_fight(d, "答应的事拖了三次：%s" % p.get("what", ""), 10)
    if changed:
        d["ledgers"] = led


def _ledger_lines(d):
    led = d.get("ledgers") or {}
    out = []
    ps = [p for p in (led.get("promises") or []) if not p.get("done")]
    if ps:
        ps.sort(key=lambda p: (-int(p.get("delays", 0)), str(p.get("due") or "")))
        items = ["%s%s" % (p.get("what", ""), ("（逾期%d次）" % p["delays"]) if int(p.get("delays", 0)) else "")
                 for p in ps[:2]]
        out.append("答应还没做：" + "；".join(items))
    rs = (led.get("refusals") or [])[-2:]
    if rs:
        out.append("说过不做的：" + "；".join(str(r.get("what", ""))[:16] for r in rs))
    ms = (d.get("milestones") or [])[-2:]
    if ms:
        out.append("记着的：" + "；".join(str(m.get("what", ""))[:18] for m in ms))
    f = d.get("fight") or {}
    if f.get("active"):
        out.append("还在气头上：%s（气没消别重复吵，也别翻旧账）" % f.get("why", ""))
    return out


def _parse_when(when):
    """'HH:MM' 当天；'YYYY-MM-DD HH:MM' 指定；'+30m'/'+2h' 相对。"""
    import datetime as _dt
    now = _dt.datetime.now()
    w = str(when or "").strip()
    try:
        if w.startswith("+"):
            n, unit = int(w[1:-1]), w[-1]
            delta = _dt.timedelta(minutes=n) if unit == "m" else _dt.timedelta(hours=n)
            return (now + delta).timestamp()
        if len(w) >= 16:
            return _dt.datetime.strptime(w[:16], "%Y-%m-%d %H:%M").timestamp()
        hh, mm = map(int, w.split(":"))
        t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if t < now:
            t += _dt.timedelta(days=1)
        return t.timestamp()
    except Exception:
        return (now + _dt.timedelta(hours=1)).timestamp()


def _tick_queue(d):
    import time as _t
    q = d.get("queue") or []
    now = _t.time()
    keep = []
    due = []
    for it in q:
        if it.get("done"):
            continue
        if float(it.get("at", 0)) <= now:
            it["done"] = True
            due.append(it)
        keep.append(it)
    d["queue"] = keep[-20:]
    for it in due:
        what = str(it.get("what", ""))[:60]
        d["share"] = (d.get("share") or [])[-9:] + ["（到点了）" + what]
        _append_event("提醒", what)
    return due


def _tone_line(d):
    emo = d.get("emotions") or {}
    top = sorted(emo.items(), key=lambda kv: kv[1], reverse=True)[:2]
    top = [(k, v) for k, v in top if v >= 0.25]
    if not top:
        return ""
    tone = {
        "curious": "好奇，会多问两句", "happy": "轻快，愿意多说", "worry": "惦记着，会追问一句",
        "sad": "情绪低，别强装开心", "bored": "提不起劲，话短", "tired": "累了，回得短，别硬撑",
        "jealous": "有点酸，嘴上不承认", "angry": "还带着气，语气硬", "surprised": "刚被惊到，反应快",
    }
    parts = [tone.get(k, EMOTION_CN.get(k, k)) for k, _ in top]
    line = "此刻语气：" + "、".join(parts)
    # 组合只给"味道"，不给名字
    def v(k):
        return float(emo.get(k, 0))
    if v("jealous") + v("sad") >= 0.9:
        line += "；有点别扭，说话绕一下"
    elif v("worry") + v("sad") >= 0.9:
        line += "；心里软，语气放轻"
    elif v("tired") + v("angry") >= 0.9:
        line += "；没耐心，别被多问"
    return line


def _render(d):
    now = datetime.datetime.now()
    wd = now.weekday()
    today_text, meta = _ensure_life(d, now)
    # 日常里的精力/心情优先（默认值才覆盖）
    try:
        if meta.get("energy") is not None and abs(float(d.get("energy", 0.7)) - 0.7) < 1e-6:
            d["energy"] = float(meta["energy"])
    except Exception:
        pass
    if meta.get("mood") and str(d.get("mood") or "平静") in ("平静", "", "None"):
        d["mood"] = str(meta["mood"])[:12]

    lines = ["【你现在的状态】（自用，不要照念）"]
    lines.append("此刻：%s 周%s，心情 %s，精力 %.1f" % (
        now.strftime("%m-%d"), "一二三四五六日"[wd], d.get("mood"), float(d.get("energy", 0.7))))
    _tier, _tier_guide = _trust_tier(int(d.get("trust", 55)))
    _ipos, _ipos_hint = _intimacy_pos(float(d.get("intimacy", 0.2)))
    lines.append("信任：%s（%s）｜亲密度：%s%s" % (
        _tier, _tier_guide, _ipos, ("，" + _ipos_hint) if _ipos_hint else ""))
    for _ln in _ledger_lines(d):
        lines.append(_ln)
    _tone = _tone_line(d)
    if _tone:
        lines.append(_tone)
    _ang = _active_anger(d, now)
    if _ang:
        parts = ["%s（因为%s，%s 起）" % (a.get("who"), a.get("why") or "没说清", str(a.get("since") or "")[-5:])
                 for a in _ang]
        lines.append("还在生气：" + "；".join(parts))
        lines.append("这一轮照样带着气：别突然当成没事，也别把火撒给不相干的人；等对方道歉或把话说清楚才消。")
    if today_text:
        lines.append("你今天的日常：%s" % today_text)
    if d.get("doing"):
        lines.append("正在：%s" % d["doing"])
    if d.get("today"):
        lines.append("今天发生：" + "；".join(d["today"][-5:]))
    if d.get("important"):
        lines.append("重要（优先记住）：" + "；".join(d["important"][-5:]))
    fu = [f for f in d.get("followups", []) if not f.get("done")]
    if fu:
        lines.append("待跟进：" + "；".join("%s%s" % (f.get("what", ""), ("（%s）" % f["due"]) if f.get("due") else "") for f in fu[-5:]))
    if d.get("last_topic"):
        lines.append("上次聊到：%s" % d["last_topic"])
    _q = [x for x in (d.get("queue") or []) if not x.get("done")][:3]
    if _q:
        import time as _t3
        _qs = ["%s %s" % (_t3.strftime("%m-%d %H:%M", _t3.localtime(float(x.get("at", 0)))), str(x.get("what", ""))[:30]) for x in _q]
        lines.append("排着的事：" + "；".join(_qs) + "（到点会提醒你，别忘）")
    _ev = _recent_events(6)
    if _ev:
        import time as _t2
        _parts = []
        for _r in _ev:
            _hhmm = _t2.strftime("%H:%M", _t2.localtime(float(_r.get("ts", 0))))
            _parts.append("%s[%s]%s" % (_hhmm, _r.get("source", ""), str(_r.get("text", ""))[:28]))
        lines.append("最近发生（跨渠道）：" + "；".join(_parts))
    _rel = _load_relations()
    if _rel:
        _rs = ["%s（%s%s）" % (k, v.get("kind", ""), ("，" + v["note"]) if v.get("note") else "")
               for k, v in list(_rel.items())[:6]]
        lines.append("认识的人：" + "；".join(_rs))
    _it = _load_interests()
    if _it:
        # 2026-12-03：top4 走「24h 疲劳」排序（窗口内刚提过的 score 打 0.5 折）；
        # 开关关时 rank_interests 就是纯按 score，与旧排序一致；出错回退旧排序。
        _top = []
        if _fatigue is not None:
            try:
                _top = _fatigue.rank_interests(_it, 4)
            except Exception as _e:
                logger.info("state_core 兴趣疲劳排序失败，回退旧排序: %s" % str(_e)[:80])
        if not _top:
            try:
                _top = sorted(_it.items(), key=lambda kv: float(kv[1].get("score", 0)), reverse=True)[:4]
            except Exception as _e:
                logger.info("state_core 兴趣排序失败，跳过: %s" % str(_e)[:80])
                _top = []
        if _top:
            lines.append("最近上心的：" + "、".join("%s(%s次)" % (k, v.get("count", 1)) for k, v in _top))
    _share = [str(x) for x in (d.get("share") or [])][-5:]
    if _share:
        lines.append("攒着想跟他说的：" + "；".join(_share))
        lines.append("攒到 3 条、或者隔了半天再说，一次挑一条；别看见什么都立刻发。")
    # 最近被纠正的点（night_review.py 每晚写）
    try:
        _corr = json.load(open(os.path.join(BASE, "corrections.json"), encoding="utf-8"))
        _cut = (now - datetime.timedelta(days=7)).date().isoformat()
        _recent = [c for c in _corr if str(c.get("date") or "") >= _cut][-3:]
        if _recent:
            lines.append("最近你答错、被纠正过的：" + "；".join(
                "%s（正确的是：%s）" % (c.get("point"), c.get("right")) for c in _recent))
    except Exception:
        pass
    lines.append("状态变了就调 update_state；要发语音用 say_voice。"
                 "发语音时说的要是口语：短句、带语气词，像真的开口，别念书面语、别带列表和括号。这些都别念出来。")
    return "\n".join(lines)


RELATIONS_FILE = os.path.join(BASE, "relations.json")
# 2026-12-02：原来写死「小满 = 我自己」，部署到云端小鱼身上让她把自己认成小满
# （私聊里把主人叫成「小满」、给 B 站取名说「叫小满」）。改成按端注入：main.py 用
# persona_id 调 set_self_name()，关系簿再按「我是谁」生成默认值。
SELF_NAME = "小满"
_SELF_ALIASES = {"小鱼": ("柳如絮",), "柳如絮": ("小鱼",)}


def set_self_name(name: str) -> None:
    global SELF_NAME
    name = str(name or "").strip()
    if name:
        SELF_NAME = name


def _relation_seed() -> dict:
    me = SELF_NAME
    seed = {"主人": "主人", me: "我自己"}
    for alias in _SELF_ALIASES.get(me, ()):
        seed[alias] = "我自己（另一个名字）"
    for other, kind in (("柳如絮", "家人（姐姐）"), ("小鱼", "另一个数字生命（腾讯云）"),
                        ("小满", "另一个数字生命（手机上的妹妹）")):
        seed.setdefault(other, kind)
    return seed


def _load_relations():
    try:
        d = json.load(open(RELATIONS_FILE, encoding="utf-8"))
    except Exception:
        d = {}
    for k, v in _relation_seed().items():
        d.setdefault(k, {"kind": v, "note": "", "last": ""})
    return d


def _note_relation(name, kind="", note=""):
    import time as _t
    name = str(name).strip()[:16]
    if not name:
        return False
    try:
        os.makedirs(BASE, exist_ok=True)
        with _FILE_LOCK:
            d = _load_relations()
            it = d.get(name) or {"kind": kind or "朋友", "note": "", "last": ""}
            if kind:
                it["kind"] = str(kind)[:20]
            if note:
                it["note"] = str(note)[:60]
            it["last"] = _t.strftime("%Y-%m-%d")
            d[name] = it
            json.dump(d, open(RELATIONS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False

EVENTS_FILE = os.path.join(BASE, "events.jsonl")
INTERESTS_FILE = os.path.join(BASE, "interests.json")


def _append_event(source, text, who=""):
    """统一时间线：QQ / 手机 / B站 / ntfy 的事件都写这一份。"""
    import json as _j, time as _t
    rec = {"ts": _t.time(), "source": str(source)[:20], "who": str(who)[:24], "text": str(text)[:120]}
    try:
        os.makedirs(BASE, exist_ok=True)
        with _FILE_LOCK:
            with open(EVENTS_FILE, "a", encoding="utf-8") as f:
                f.write(_j.dumps(rec, ensure_ascii=False) + "\n")
            # 超过 5000 行就截断
            try:
                lines = open(EVENTS_FILE, encoding="utf-8").read().splitlines()
                if len(lines) > 5000:
                    open(EVENTS_FILE, "w", encoding="utf-8").write("\n".join(lines[-3000:]) + "\n")
            except Exception:
                pass
    except Exception:
        pass


def _recent_events(limit=6, hours=24):
    import json as _j, time as _t
    try:
        cutoff = _t.time() - hours * 3600
        rows = []
        for line in open(EVENTS_FILE, encoding="utf-8").read().splitlines()[-300:]:
            try:
                r = _j.loads(line)
            except Exception:
                continue
            if float(r.get("ts", 0)) >= cutoff:
                rows.append(r)
        return rows[-limit:]
    except Exception:
        return []


def _load_interests():
    try:
        return json.load(open(INTERESTS_FILE, encoding="utf-8"))
    except Exception:
        return {}


def _bump_interest(topic, weight=1.0, why=""):
    import time as _t
    topic = str(topic).strip()[:20]
    if not topic:
        return False
    try:
        os.makedirs(BASE, exist_ok=True)
        with _FILE_LOCK:
            data = _load_interests()
            it = data.get(topic) or {"score": 0.0, "count": 0}
            it["score"] = round(float(it.get("score", 0)) + float(weight), 2)
            it["count"] = int(it.get("count", 0)) + 1
            it["last"] = _t.strftime("%Y-%m-%d")
            if why:
                it["why"] = str(why)[:40]
            data[topic] = it
            json.dump(data, open(INTERESTS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False

LM_DB = os.path.join(_DATA_ROOT, "plugin_data", "astrbot_plugin_long_memory_agent", "memory.db")


def _upsert(sql_db, rid, name, content):
    con = sqlite3.connect(sql_db, timeout=10)
    cur = con.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    row = cur.execute("SELECT 1 FROM prompt_injections WHERE injection_id=?", (rid,)).fetchone()
    if row:
        cur.execute("UPDATE prompt_injections SET content=?, enabled=1, updated_at=? WHERE injection_id=?",
                    (content, now, rid))
    else:
        so = cur.execute("SELECT COALESCE(MAX(sort_order),0)+1 FROM prompt_injections").fetchone()[0]
        cur.execute("INSERT INTO prompt_injections (injection_id,name,content,enabled,builtin,sort_order,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", (rid, name, content, 1, 0, so, now, now))
    con.commit()
    con.close()


def _sync_db_locked():
    """把状态写进她每次都读的规则表（她的回复不走标准 llm_request 钩子）。"""
    d = _rotate(_load())
    _ensure_life(d, datetime.datetime.now())
    _save(d)
    _upsert(LM_DB, "state.live", "当前状态（自动生成）", _render(d))
    try:
        styles = json.load(open(os.path.join(BASE, "group_styles.json"), encoding="utf-8"))
    except Exception:
        styles = {}
    if styles:
        lines = ["【群风格对照】（按当前群号对号入座；私聊用 private 那条）"]
        for k, v in styles.items():
            lines.append("%s：%s" % (k, v))
        _upsert(LM_DB, "state.groups", "群风格对照（自动生成）", "\n".join(lines))


def sync_db():
    with _StateLock():
        return _sync_db_locked()


_FILE_LOCK = threading.Lock()


class _StateLock:
    """state.json 的写锁（合并进长程记忆后只在单进程内需要）。"""

    def __enter__(self):
        _FILE_LOCK.acquire()
        return self

    def __exit__(self, *exc):
        _FILE_LOCK.release()
        return False




# ---------------------------------------------------------------- 合并后的入口
def set_last_topic(topic):
    """把「上次聊到哪儿」写回 state.json（同一进程写，不再抢跨进程锁）。"""
    topic = " ".join(str(topic or "").split())[:40]
    if not topic:
        return False
    try:
        with _StateLock():
            d = _load()
            if str(d.get("last_topic") or "") == topic:
                return True
            d["last_topic"] = topic
            _save(d)
        return True
    except Exception:
        return False


def queue_action(what, when):
    d = _rotate(_load())
    at = _parse_when(when)
    d.setdefault("queue", []).append(
        {"what": str(what)[:60], "at": at, "done": False, "created": __import__("time").time()})
    _save(d)
    return "排上了：%s（%s）" % (what, when)


def note_friend(name, kind="", note=""):
    ok = _note_relation(name, kind, note)
    return "记下了：%s" % name if ok else "没记上"


def note_interest(topic, why=""):
    ok = _bump_interest(topic, 1.0, why)
    return "记下了：%s" % topic if ok else "没记上"


def record_ledger(action, what="", due="", level=1):
    import datetime as _dt
    d = _rotate(_load())
    act = str(action or "").strip().lower()
    what = " ".join(str(what or "").split())[:40]
    led = d.setdefault("ledgers", {})
    for k in LEDGER_KEYS:
        led.setdefault(k, [])
    now_s = _dt.datetime.now().strftime("%Y-%m-%d")
    if act == "promise" and what:
        led["promises"].append({"what": what, "due": str(due or "")[:12], "delays": 0, "created": now_s})
    elif act in ("boundary_passive", "boundary_active") and what:
        led["boundaries"].append({"what": what, "kind": act, "at": now_s})
        _start_fight(d, ("他碰你底线：%s" if act == "boundary_passive" else "说了不做还坚持：%s") % what,
                     18 if act == "boundary_passive" else 22)
    elif act == "refuse" and what:
        seen = [r for r in led["refusals"] if what[:6] in str(r.get("what", ""))]
        led["refusals"] = (led["refusals"] + [{"what": what, "at": now_s}])[-10:]
        if seen:
            _start_fight(d, "这件事你说过不做，他还提：%s" % what, 22)
    elif act == "apologize":
        lv = max(1, min(3, int(level or 1)))
        d["trust"] = min(100, int(d.get("trust", 55)) + (2, 4, 6)[lv - 1])
        emo = d.get("emotions") or {}
        emo["angry"] = max(0.0, float(emo.get("angry", 0)) - (0.1, 0.18, 0.25)[lv - 1])
        d["emotions"] = emo
        if float(emo.get("angry", 0)) < 0.2:
            d["fight"] = {}
        led["reconcile"].append({"level": lv, "at": now_s})
    elif act == "milestone" and what:
        kind = next((k for k in MILESTONE_TYPES if k in what), "")
        if not kind:
            return "里程碑不在六种里：表白/第一次用亲密的叫法/一起扛过事/重要日子/郑重的承诺/吵过又修好"
        have = [m for m in (d.get("milestones") or []) if m.get("kind") == kind]
        if have:
            return "这个里程碑已经记过了：%s" % kind
        if len(d.get("milestones") or []) >= len(MILESTONE_TYPES):
            return "六种里程碑都满了"
        d["milestones"] = (d.get("milestones") or []) + [{"what": what, "kind": kind, "at": now_s}]
        d["trust"] = min(100, int(d.get("trust", 55)) + 2)
    else:
        return "没记：action 不认识或 what 为空"
    d["ledgers"] = led
    _save(d)
    return "记下了：%s" % act


def promise_done(what=""):
    d = _rotate(_load())
    led = d.setdefault("ledgers", {})
    key = str(what or "")[:10]
    hit = False
    for p in led.get("promises") or []:
        if not p.get("done") and key and key in str(p.get("what", "")):
            p["done"] = True
            hit = True
    if hit:
        d["trust"] = min(100, int(d.get("trust", 55)) + 3)
        _save(d)
        return "兑现了：%s" % what
    return "没找到这条承诺：%s" % what


def update_state(mood="", energy=-1, doing="", event_today="", important="",
                 followup="", followup_due="", done_followup="",
                 last_topic="", anger_who="", anger_why="",
                 anger_hours=24, calm_who="",
                 share_add="", share_clear=False):
    d = _rotate(_load())
    _mood = str(mood or "")
    if any(k in _mood for k in ("开心", "高兴", "愉快")):
        _nudge(d, "happy", 0.3); _nudge(d, "curious", 0.1)
    if any(k in _mood for k in ("难过", "低落", "失落")):
        _nudge(d, "sad", 0.3)
    if any(k in _mood for k in ("生气", "烦", "气")):
        _nudge(d, "angry", 0.3)
    if any(k in _mood for k in ("累", "困", "疲惫")):
        _nudge(d, "tired", 0.3)
    if any(k in _mood for k in ("紧张", "担心", "不安")):
        _nudge(d, "worry", 0.3)
    if any(k in _mood for k in ("无聊", "闷")):
        _nudge(d, "bored", 0.3)
    if mood:
        d["mood"] = mood[:20]
    if energy is not None and float(energy) >= 0:
        d["energy"] = max(0.0, min(1.0, float(energy)))
    if doing:
        d["doing"] = doing[:40]
    if event_today:
        d["today"] = (d.get("today") or [])[-9:] + [event_today[:60]]
    if important:
        d["important"] = (d.get("important") or [])[-9:] + [important[:60]]
    if followup:
        fus = d.get("followups") or []
        fus.append({"what": followup[:40], "due": (followup_due or "")[:12], "done": False})
        d["followups"] = fus[-10:]
    if done_followup:
        for f in d.get("followups") or []:
            if done_followup[:6] in str(f.get("what", "")):
                f["done"] = True
    if last_topic:
        d["last_topic"] = last_topic[:60]
    if anger_who:
        now = datetime.datetime.now()
        try:
            hrs = max(1.0, min(72.0, float(anger_hours)))
        except Exception:
            hrs = 24.0
        ang = [a for a in (d.get("anger") or []) if str(a.get("who")) != anger_who[:12]]
        ang.append({"who": anger_who[:12], "why": (anger_why or "")[:40],
                    "since": now.strftime("%Y-%m-%d %H:%M"),
                    "until": (now + datetime.timedelta(hours=hrs)).strftime("%Y-%m-%d %H:%M")})
        d["anger"] = ang[-5:]
    if share_add:
        sh = d.get("share") or []
        d["share"] = (sh + [share_add[:60]])[-10:]
    if share_clear:
        d["share"] = []
    if calm_who:
        if calm_who.strip() in ("全部", "all", "所有人"):
            d["anger"] = []
        else:
            d["anger"] = [a for a in (d.get("anger") or [])
                          if calm_who[:6] not in str(a.get("who", ""))]
    _save(d)
    try:
        sync_db()
    except Exception as e:
        logger.warning("state_core 同步失败: %s" % e)
    return "状态已更新。"


LIFE_PARAMS = {
    "autonomous_sample_rate": (0.0, 0.15, "主动开口的概率，0=只在被叫时说话"),
    "max_actions_per_hour": (2, 12, "每小时最多动作次数"),
    "group_cooldown_seconds": (60, 600, "同一群两次发言的最小间隔（秒）"),
}


def lm_config_path():
    return os.path.join(_DATA_ROOT, "config", "astrbot_plugin_long_memory_agent_config.json")


def _life_log(record):
    try:
        with _FILE_LOCK:
            with open(os.path.join(BASE, "life_settings.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning("state_core 记录参数变更失败: %s" % str(e)[:80])


def adjust_life(param, value, reason=""):
    key = str(param or "").strip()
    if key not in LIFE_PARAMS:
        return "这个参数不能调。能调的只有：" + "、".join(LIFE_PARAMS)
    lo, hi, desc = LIFE_PARAMS[key]
    try:
        val = float(value)
    except Exception:
        return "值必须是数字。"
    if not (lo <= val <= hi):
        return "超出范围：%s 只能在 %s ~ %s 之间（%s）。被拒绝了，不是你写错了。" % (
            key, lo, hi, desc)
    if key != "autonomous_sample_rate":
        val = int(round(val))
    else:
        val = round(val, 2)
    path = lm_config_path()
    try:
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except Exception as e:
        return "读不到自己的配置，这次先不改：%s" % str(e)[:60]
    old = cfg.get(key)
    cfg[key] = val
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        return "写入失败，没改成：%s" % str(e)[:60]
    try:
        with open(path, encoding="utf-8-sig") as f:
            back = json.load(f).get(key)
    except Exception:
        back = None
    ok = str(back) == str(val)
    _life_log({"at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "param": key, "old": old, "new": val,
               "reason": str(reason or "")[:60], "verified": ok})
    if not ok:
        return "写进去了但读回来对不上（%s），建议回滚。" % back
    return "改好了：%s %s → %s（%s）。这一轮就按新值走，觉得不对可以说「回滚」。" % (
        key, old, back, desc)


def life_rollback():
    log_path = os.path.join(BASE, "life_settings.jsonl")
    try:
        with open(log_path, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except Exception:
        return "没有可回滚的记录。"
    rows = [r for r in rows if not r.get("rollback")]
    if not rows:
        return "没有可回滚的记录。"
    last = rows[-1]
    key, old = last.get("param"), last.get("old")
    if key not in LIFE_PARAMS or old is None:
        return "最后一条记录不能回滚。"
    path = lm_config_path()
    try:
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        cur = cfg.get(key)
        cfg[key] = old
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        return "回滚失败：%s" % str(e)[:60]
    _life_log({"at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "param": key, "old": cur, "new": old,
               "reason": "回滚", "rollback": True, "verified": True})
    return "已回滚：%s %s → %s。" % (key, cur, old)


def read_state():
    return _render(_rotate(_load()))


def sync_db_safe():
    try:
        sync_db()
        return True
    except Exception as e:
        logger.warning("state_core 同步失败: %s" % e)
        return False
