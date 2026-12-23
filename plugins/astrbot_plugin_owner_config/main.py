import json
import os
import shutil
from typing import Any

from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_config_path


class OwnerConfigPlugin(Star):
    """主人专属配置台。

    只有出现在 cmd_config.json 的 admins_id 列表里的主人，
    才能通过 QQ / webchat 读写 AstrBot 的全部核心配置。
    其他任何人调用一律拒绝。
    """

    # 危险项：禁止从聊天里改，避免把自己锁在门外
    DENY_PREFIX = (
        "dashboard.password",
        "dashboard.pbkdf2_password",
        "dashboard.jwt_secret",
        "admins_id",
    )

    def __init__(self, context: Context, config=None):
        super().__init__(context)

    # ---------- 配置读写 ----------
    def _load(self) -> dict:
        with open(get_astrbot_config_path(), encoding="utf-8-sig") as f:
            return json.load(f)

    def _save(self, data: dict) -> None:
        path = get_astrbot_config_path()
        try:
            shutil.copy2(path, path + ".bak-ownercfg")
        except OSError:
            pass
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        os.replace(tmp, path)

    def _is_owner(self, event: AstrMessageEvent) -> bool:
        try:
            owners = {str(x) for x in self._load().get("admins_id", [])}
        except Exception:
            return False
        return str(event.get_sender_id()) in owners

    # ---------- 路径工具 ----------
    @staticmethod
    def _get(data: Any, path: str) -> Any:
        cur = data
        for part in path.split("."):
            cur = cur[int(part)] if isinstance(cur, list) else cur[part]
        return cur

    @staticmethod
    def _set(data: Any, path: str, value: Any) -> None:
        parts = path.split(".")
        cur = data
        for p in parts[:-1]:
            cur = cur[int(p)] if isinstance(cur, list) else cur[p]
        last = parts[-1]
        if isinstance(cur, list):
            cur[int(last)] = value
        else:
            cur[last] = value

    @staticmethod
    def _coerce(raw: str) -> Any:
        low = raw.lower()
        if low in ("true", "false"):
            return low == "true"
        if low in ("null", "none"):
            return None
        try:
            return json.loads(raw)
        except Exception:
            return raw

    def _safe_get(self, cfg: dict, path: str) -> Any:
        try:
            return self._get(cfg, path)
        except Exception:
            return None

    # ---------- 命令 ----------
    @filter.command("cfg", alias={"配置台"})
    async def on_cfg(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            await event.send(MessageChain().plain("⛔ 这个只有我主人才能用。"))
            return

        toks = event.message_str.strip().split()
        args = (
            toks[1:]
            if toks and toks[0].lstrip("/").lower() in ("cfg", "配置台")
            else toks
        )

        if not args:
            await event.send(MessageChain().plain(self._help()))
            return

        sub = args[0].lower()
        try:
            if sub == "providers":
                out = self._do_providers()
            elif sub == "model":
                out = (
                    self._do_model(args[1])
                    if len(args) > 1
                    else "用法：/cfg model <模型id>\n先用 /cfg providers 看有哪些"
                )
            elif sub == "list":
                out = self._do_list(args[1] if len(args) > 1 else "")
            elif sub == "get":
                out = (
                    self._do_get(args[1])
                    if len(args) > 1
                    else "用法：/cfg get <键路径>\n例：/cfg get agent_runner.config.model.provider_id"
                )
            elif sub == "set":
                out = (
                    self._do_set(args[1], " ".join(args[2:]))
                    if len(args) > 2
                    else "用法：/cfg set <键路径> <值>\n例：/cfg set agent_runner.config.model.provider_id dashscope/qwen-plus"
                )
            else:
                out = self._help()
        except Exception as e:
            out = f"❌ 出错了：{type(e).__name__}: {e}"

        await event.send(MessageChain().plain(out))

    def _help(self) -> str:
        return (
            "🔧 主人配置台\n"
            "──────────\n"
            "/cfg providers — 看所有模型\n"
            "/cfg model <id> — 切换主模型\n"
            "/cfg list [关键词] — 浏览配置\n"
            "/cfg get <键路径> — 查看某项\n"
            "/cfg set <键路径> <值> — 修改\n"
            "──────────\n"
            "键路径用点号分层，例：\n"
            "agent_runner.config.model.provider_id\n"
            "provider_settings.web_search\n"
            "⚠ 改完多数配置要重启才生效"
        )

    def _do_providers(self) -> str:
        cfg = self._load()
        cur = self._safe_get(cfg, "agent_runner.config.model.provider_id")
        lines = []
        for p in cfg.get("provider", []):
            if not isinstance(p, dict) or p.get("provider_type") != "chat_completion":
                continue
            pid = p.get("id", "?")
            mark = "  ← 主模型" if pid == cur else ""
            en = "启用" if p.get("enable") else "禁用"
            lines.append(f"  {pid} [{en}]{mark}")
        return "📦 聊天模型：\n" + "\n".join(lines) if lines else "没有可用的聊天模型"

    def _do_model(self, pid: str) -> str:
        cfg = self._load()
        ids = {p.get("id") for p in cfg.get("provider", []) if isinstance(p, dict)}
        if pid not in ids:
            return f"❌ 没有这个模型：{pid}\n用 /cfg providers 看可用的"
        old = self._safe_get(cfg, "agent_runner.config.model.provider_id")
        self._set(cfg, "agent_runner.config.model.provider_id", pid)
        self._save(cfg)
        return f"✅ 主模型已切换\n{old} → {pid}\n（重启后完全生效）"

    def _do_list(self, kw: str) -> str:
        cfg = self._load()
        out: list[str] = []

        def walk(node, path):
            if len(out) >= 40:
                return
            if isinstance(node, dict):
                for k, v in node.items():
                    p = f"{path}.{k}" if path else k
                    if not isinstance(v, (dict, list)):
                        if not kw or kw.lower() in p.lower():
                            out.append(f"  {p} = {json.dumps(v, ensure_ascii=False)[:55]}")
                    else:
                        if kw and kw.lower() in p.lower():
                            out.append(f"  {p} = ...")
                        walk(v, p)

        walk(cfg, "")
        if not out:
            return f"没找到含「{kw}」的配置项"
        more = "\n  ...（还有更多，换个关键词）" if len(out) >= 40 else ""
        return "📋 配置项：\n" + "\n".join(out) + more

    def _do_get(self, path: str) -> str:
        cfg = self._load()
        try:
            val = self._get(cfg, path)
        except Exception as e:
            return f"❌ 读不到：{path}\n({type(e).__name__})"
        if isinstance(val, (dict, list)):
            s = json.dumps(val, ensure_ascii=False, indent=2)
        else:
            s = str(val)
        if len(s) > 1500:
            s = s[:1500] + "\n...（过长已截断）"
        return f"🔍 {path} =\n{s}"

    def _do_set(self, path: str, raw: str) -> str:
        if any(path.startswith(d) for d in self.DENY_PREFIX):
            return f"⛔ 出于安全考虑，禁止通过聊天修改：{path}\n（防止把自己锁在门外）"
        cfg = self._load()
        old = self._safe_get(cfg, path)
        if old is None and not self._path_exists(cfg, path):
            return f"❌ 这个键不存在：{path}\n先用 /cfg list <关键词> 找到正确的键"
        val = self._coerce(raw)
        self._set(cfg, path, val)
        self._save(cfg)
        fmt = lambda x: json.dumps(x, ensure_ascii=False)[:80]
        return (
            f"✅ 已修改\n{path}\n旧值：{fmt(old)}\n新值：{fmt(val)}\n（多数配置需重启生效）"
        )

    def _path_exists(self, cfg: dict, path: str) -> bool:
        try:
            self._get(cfg, path)
            return True
        except Exception:
            return False
