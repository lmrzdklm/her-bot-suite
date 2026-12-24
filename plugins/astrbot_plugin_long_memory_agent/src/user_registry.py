# -*- coding: utf-8 -*-
"""QQ 花名册（原 astrbot_plugin_qq_recognize，已并入长程记忆）。

数据仍留在 data/plugin_data/astrbot_plugin_qq_recognize/plugin_data/
astrbot_plugin_qq_recognize/registry.json，配置仍读
data/config/astrbot_plugin_qq_recognize_config.json（auto_learn / owner_ids），
所以合并前后数据与开关行为一致；合并后不再单独占一个插件位。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from astrbot.api import logger

def _lm_data_root():
    _d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(9):
        if os.path.basename(_d) == "data" and os.path.isdir(os.path.join(_d, "plugin_data")):
            return _d
        _d = os.path.dirname(_d)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


_DATA_ROOT = _lm_data_root()
DATA_DIR = os.path.join(
    _DATA_ROOT, "plugin_data", "astrbot_plugin_qq_recognize",
    "plugin_data", "astrbot_plugin_qq_recognize")
REGISTRY = os.path.join(DATA_DIR, "registry.json")
CONF = os.path.join(_DATA_ROOT, "config", "astrbot_plugin_qq_recognize_config.json")

SEED = {
    "3447861932": {
        "nicknames": ["晴空与丝荧"],
        "notes": "主人。大一学生，地质学专业，爱上课摸鱼；急躁爱戳屏，同一个问题能连问三遍。",
        "identity": "Bot 的主人（管理员）",
        "first_seen": 0,
        "last_seen": 0,
    },
}


def _config() -> dict[str, Any]:
    try:
        with open(CONF, encoding="utf-8-sig") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def auto_learn_enabled() -> bool:
    return bool(_config().get("auto_learn", True))


def owner_ids() -> list[str]:
    owners = _config().get("owner_ids") or ["3447861932"]
    return [str(x) for x in owners]


def load() -> dict[str, Any]:
    try:
        with open(REGISTRY, encoding="utf-8") as f:
            data = json.load(f)
        for qq, e in SEED.items():
            data.setdefault(qq, e)
        return data
    except Exception:
        return dict(SEED)


def save(registry: dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = REGISTRY + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(registry, f, ensure_ascii=False, indent=1)
    os.replace(tmp, REGISTRY)


def _entry(registry: dict[str, Any], qq: str) -> dict[str, Any]:
    e = registry.setdefault(
        qq, {"nicknames": [], "notes": "", "identity": "", "first_seen": 0, "last_seen": 0})
    e.setdefault("nicknames", [])
    e.setdefault("notes", "")
    e.setdefault("identity", "")
    return e


def learn(qq: str, name: str) -> None:
    """谁说话就记谁：昵称史 + 首末次活跃时间。"""
    qq = str(qq or "").strip()
    if not qq.isdigit() or len(qq) < 5:
        return
    registry = load()
    now = time.time()
    e = _entry(registry, qq)
    changed = False
    if not e.get("first_seen"):
        e["first_seen"] = now
        changed = True
    e["last_seen"] = now
    name = str(name or "").strip()
    if name and name not in e["nicknames"] and len(e["nicknames"]) < 30:
        e["nicknames"].append(name)
        changed = True
    if changed:
        save(registry)


def identify(qq: str) -> str:
    qq = str(qq or "").strip().strip("'\"")
    e = load().get(qq)
    if not e:
        return f"花名册里没有 {qq}——还没见过这个人，或号码记错了。"
    nicks = " → ".join(e.get("nicknames", [])[-5:]) or "（无记录）"
    last = time.strftime("%m-%d %H:%M", time.localtime(e["last_seen"])) if e.get("last_seen") else "未知"
    first = time.strftime("%m-%d", time.localtime(e["first_seen"])) if e.get("first_seen") else "未知"
    parts = [f"QQ {qq}", f"昵称史: {nicks}"]
    profile = e.get("profile") or {}
    if isinstance(profile, dict):
        if profile.get("card"):
            parts.append(f"群名片: {profile['card']}")
        if profile.get("role_name"):
            parts.append(f"群身份: {profile['role_name']}")
        if profile.get("birthday"):
            parts.append(f"生日: {profile['birthday']}")
        if profile.get("group_id"):
            parts.append(f"所在群: {profile['group_id']}")
    if e.get("identity"):
        parts.append(f"身份: {e['identity']}")
    if e.get("notes"):
        parts.append(f"备注: {e['notes']}")
    parts.append(f"首次见到 {first} / 最后活跃 {last}")
    return "\n".join(parts)


def find(keyword: str) -> str:
    kw = str(keyword or "").strip()
    if not kw:
        return "关键词不能为空。"
    hits = []
    for qq, e in load().items():
        profile = e.get("profile") if isinstance(e.get("profile"), dict) else {}
        hay = (
            " ".join(e.get("nicknames", []))
            + " " + str(e.get("notes", ""))
            + " " + str(e.get("identity", ""))
            + " " + str(profile.get("card", ""))
        )
        if kw in hay:
            nick = e["nicknames"][-1] if e.get("nicknames") else "?"
            hits.append(f"{nick}（{qq}）")
    return "、".join(hits[:10]) if hits else f"没找到含「{keyword}」的人。"


def remember(qq: str, note: str, identity: str = "", sender: str = "") -> str:
    owners = owner_ids()
    if sender and str(sender) not in owners:
        return f"只有主人才能登记花名册（你：{sender}）。"
    qq = str(qq or "").strip().strip("'\"")
    if not qq.isdigit():
        return "qq 必须是纯数字。"
    registry = load()
    e = _entry(registry, qq)
    if note:
        e["notes"] = str(note)[:300]
    if identity:
        e["identity"] = str(identity)[:120]
    try:
        save(registry)
    except Exception as error:
        logger.warning("长程记忆：花名册写入失败：%s", str(error)[:80])
        return "没登记上（写文件失败）。"
    return f"已登记 {qq}：{e.get('identity') or ''} {e.get('notes') or ''}".strip()


def merge_profile(qq: str, profile: dict[str, Any]) -> bool:
    """把外部（AstrNa）查到的群身份/生日/名片合并进花名册人物档案。

    只写花名册自己的 registry.json，不碰对方插件的数据；内容没变就不写盘。
    返回是否真的写入了新内容。
    """
    qq = str(qq or "").strip().strip("'\"")
    if not qq.isdigit() or not isinstance(profile, dict):
        return False
    clean: dict[str, str] = {}
    for key in ("card", "nickname", "role", "role_name", "title", "group_id"):
        value = str(profile.get(key) or "").strip()
        if value:
            clean[key] = value[:120]
    birthday = profile.get("birthday")
    if isinstance(birthday, dict):
        month = str(birthday.get("month") or "").strip()
        day = str(birthday.get("day") or "").strip()
        if month and day:
            clean["birthday"] = f"{int(month):02d}-{int(day):02d}"
    if not clean:
        return False
    registry = load()
    e = _entry(registry, qq)
    existing = e.get("profile") if isinstance(e.get("profile"), dict) else {}
    changed = False
    for key, value in clean.items():
        if existing.get(key) != value:
            existing[key] = value
            changed = True
    if not changed:
        return False
    existing["updated_at"] = time.time()
    e["profile"] = existing
    try:
        save(registry)
    except Exception as error:
        logger.warning("长程记忆：花名册群资料写入失败：%s", str(error)[:80])
        return False
    return True
