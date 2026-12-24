"""astrbot_plugin_her_suite —— 把多个 AstrBot 插件与技能收进一个插件包。

AstrBot 本身假定「一个插件目录 = 一个 Star 类」。这里在套件自己的 Star 里
把 vendored 目录下的子插件逐个载入，并复刻 AstrBot 插件管理器对外的那几件事：

- 给每个子插件建立 StarMetadata（名字/作者/版本/模块路径指向子模块）；
- 实例化子插件的 Star 类（传入它自己的 AstrBotConfig，沿用原配置文件）；
- 把该子插件声明的 handler 和 LLM 工具绑定到它的实例上；
- 子插件的开关跟随套件的 activated 状态（代理元数据），套件被停用即全部停用；
- 套件卸载/重载时调用子插件的 terminate，并把子插件模块从 sys.modules 清掉。

子插件里的 data/plugin_data/<原名>、data/config/<原目录名>_config.json 都保持原样，
所以换到套件上不需要迁移数据。
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import json
import os
import shutil
import sys
import traceback
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable

import yaml

from astrbot.api import AstrBotConfig, logger
from astrbot.api.star import Context, Star
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.star import StarMetadata, star_map, star_registry
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_data_path,
)

try:
    from .media_compat import install_media_compat, uninstall_media_compat
except Exception:  # pragma: no cover - 兼容以顶层模块方式载入
    try:
        from media_compat import install_media_compat, uninstall_media_compat
    except Exception:
        def install_media_compat(logger=None):
            return False

        def uninstall_media_compat():
            return None

PLUGIN_DIR = Path(__file__).resolve().parent
VENDOR_DIR = PLUGIN_DIR / "vendored"
SKILLS_DIR = PLUGIN_DIR / "skills"
MANIFEST_PATH = PLUGIN_DIR / "manifest.json"
SUITE_NAME = "astrbot_plugin_her_suite"


def _under(module_path: str | None, prefix: str) -> bool:
    return bool(
        module_path
        and (module_path == prefix or module_path.startswith(prefix + "."))
    )


def _find_star_class(module: ModuleType) -> type[Star] | None:
    """在一个模块里找继承 Star 的插件主类。"""
    candidates: list[type[Star]] = []
    for _, obj in vars(module).items():
        if (
            isinstance(obj, type)
            and issubclass(obj, Star)
            and obj is not Star
            and getattr(obj, "__module__", None) == module.__name__
        ):
            candidates.append(obj)
    if not candidates:
        return None

    # 优先 Star 子类里的「主类」命名习惯，其次取最后定义的那个（与 AstrBot
    # __init_subclass__ 的覆盖顺序一致）。
    def score(cls: type[Star]) -> tuple[int, int]:
        lowered = cls.__name__.lower()
        named = 1 if lowered.endswith(("plugin", "main", "bot")) else 0
        # 没有 @register_star 时 AstrBot 取模块级最后注册的那个
        index = list(vars(module)).index(cls.__name__) if cls.__name__ in vars(module) else -1
        return (named, index)

    return max(candidates, key=score)


class _SuiteBoundMetadata(StarMetadata):
    """子插件的元数据，activated 跟随所属套件的元数据。"""

    suite_metadata: StarMetadata | None = None

    def __init__(self, *args, **kwargs):
        object.__setattr__(self, "_self_activated", True)
        super().__init__(*args, **kwargs)

    @property
    def activated(self) -> bool:  # type: ignore[override]
        suite = getattr(self, "suite_metadata", None)
        if suite is not None:
            return bool(suite.activated)
        return bool(getattr(self, "_self_activated", True))

    @activated.setter
    def activated(self, value) -> None:  # type: ignore[override]
        object.__setattr__(self, "_self_activated", bool(value))


def _iter_function_tools() -> Iterable[Any]:
    """遍历 llm_tools.func_list（含 HandoffTool 里的具体工具）。"""
    for tool in list(getattr(llm_tools, "func_list", [])):
        yield tool
        agent = getattr(tool, "agent", None)
        inner = getattr(agent, "tools", None) if agent is not None else None
        for sub in inner or []:
            if sub is not tool:
                yield sub


class HerSuitePlugin(Star):
    """一个 Star 承载 vendored 下的全部子插件。"""

    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.config = config if config is not None else {}
        self._subplugins: list[dict[str, Any]] = []
        self._load_errors: list[dict[str, Any]] = []
        self._stopping = False
        self._load_all()
        try:
            install_media_compat(logger)
        except Exception as exc:
            logger.warning(f"[her-suite] 安装 GIF 视觉兼容补丁失败：{exc}")

    # ------------------------------------------------------------------ 配置
    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            return self.config.get(key, default)
        except Exception:
            return getattr(self.config, key, default)

    def _disabled_plugins(self) -> set[str]:
        raw = self._cfg("disabled_plugins", []) or []
        if isinstance(raw, str):
            raw = [x.strip() for x in raw.split(",") if x.strip()]
        return {str(x).strip() for x in raw if str(x).strip()}

    def _skipped_by_platform(self, entry: dict[str, Any]) -> str | None:
        needs = entry.get("requires") or []
        if isinstance(needs, str):
            needs = [needs]
        for path in needs:
            if path and not os.path.exists(path):
                return f"缺少运行环境 {path}"
        return None

    # ------------------------------------------------------------------ 清单
    def _manifest(self) -> list[dict[str, Any]]:
        if MANIFEST_PATH.exists():
            try:
                data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data = data.get("plugins", [])
                if isinstance(data, list):
                    return [x for x in data if isinstance(x, dict) and x.get("dir")]
            except Exception as exc:
                logger.error(f"[her-suite] 读取 manifest.json 失败：{exc}")
        # 没有清单时退回扫描目录，保证包还能起
        out = []
        if VENDOR_DIR.is_dir():
            for path in sorted(VENDOR_DIR.iterdir()):
                if path.is_dir() and (path / "main.py").exists():
                    out.append({"dir": path.name})
        return out

    # ------------------------------------------------------------------ 载入
    def _load_all(self) -> None:
        disabled = self._disabled_plugins()
        for entry in self._manifest():
            dirname = entry["dir"]
            if dirname in disabled:
                logger.info(f"[her-suite] 跳过已禁用子插件：{dirname}")
                continue
            skipped = self._skipped_by_platform(entry)
            if skipped:
                logger.info(f"[her-suite] 跳过子插件 {dirname}：{skipped}")
                continue
            try:
                self._load_one(entry)
            except Exception as exc:
                tb = traceback.format_exc()
                self._load_errors.append({"dir": dirname, "error": str(exc)})
                logger.error(f"[her-suite] 子插件 {dirname} 加载失败：{exc}\n{tb}")
                self._rollback(dirname)

    def _metadata_for(self, dirname: str, entry: dict[str, Any]) -> dict[str, Any]:
        meta = entry.get("metadata")
        if isinstance(meta, dict) and meta:
            return meta
        path = VENDOR_DIR / dirname / "metadata.yaml"
        if path.exists():
            try:
                loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        return {}

    def _make_config(self, dirname: str) -> AstrBotConfig | None:
        schema_path = VENDOR_DIR / dirname / "_conf_schema.json"
        if not schema_path.exists():
            return None
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"[her-suite] {dirname} 的配置 schema 解析失败：{exc}")
            return None
        cfg_path = Path(get_astrbot_config_path()) / f"{dirname}_config.json"
        try:
            return AstrBotConfig(config_path=str(cfg_path), schema=schema)
        except Exception as exc:
            logger.warning(f"[her-suite] {dirname} 的配置加载失败：{exc}")
            return None

    def _load_one(self, entry: dict[str, Any]) -> dict[str, Any]:
        dirname = entry["dir"]
        vendored = VENDOR_DIR / dirname
        if not (vendored / "main.py").exists():
            raise FileNotFoundError(f"缺少 {vendored / 'main.py'}")

        pkg_name = f"{__package__}.vendored.{dirname}"
        mod_name = pkg_name + ".main"
        module = importlib.import_module(mod_name)

        # __init_subclass__ 在导入时已往 star_map 里放了一个元数据。
        old = star_map.get(mod_name)
        cls = old.star_cls_type if old is not None else None
        if cls is None:
            cls = _find_star_class(module)
        if cls is None:
            raise RuntimeError(f"没有在 {mod_name} 找到 Star 子类")

        suite_md = star_map.get(type(self).__module__)
        if suite_md is None:
            suite_md = StarMetadata(
                name=SUITE_NAME,
                module_path=type(self).__module__,
                star_cls_type=type(self),
                star_cls=self,
                activated=True,
            )

        meta = self._metadata_for(dirname, entry)
        proxy = _SuiteBoundMetadata(
            name=meta.get("name") or dirname,
            author=meta.get("author"),
            desc=meta.get("desc") or "",
            short_desc=meta.get("short_desc"),
            version=str(meta.get("version") or ""),
            repo=meta.get("repo"),
            star_cls_type=cls,
            module_path=mod_name,
            star_cls=None,
            module=module,
            root_dir_name=dirname,
            reserved=False,
            activated=True,
            config=None,
            display_name=meta.get("display_name"),
            support_platforms=list(meta.get("support_platforms") or []),
            astrbot_version=meta.get("astrbot_version"),
            i18n=meta.get("i18n") or {},
            views=meta.get("views") or [],
        )
        proxy.suite_metadata = suite_md
        star_map[mod_name] = proxy
        if old is not None:
            star_registry[:] = [m for m in star_registry if m is not old]

        # 与 AstrBot 加载器一致：把 plugin_id 等类属性先注入，__init__ 里可能用到
        p_author, p_name = proxy.plugin_id.split("/", 1)
        setattr(cls, "name", p_name)
        setattr(cls, "author", p_author)
        setattr(cls, "plugin_id", proxy.plugin_id)

        config = self._make_config(dirname)
        proxy.config = config

        try:
            if config is not None:
                try:
                    instance = cls(context=self.context, config=config)
                except TypeError:
                    instance = cls(context=self.context)
            else:
                instance = cls(context=self.context)
        except Exception:
            raise
        proxy.star_cls = instance
        proxy.activated = True

        self._bind_handlers(pkg_name, instance)
        self._bind_llm_tools(pkg_name, mod_name, instance)
        proxy.star_handler_full_names = [
            h.handler_full_name
            for h in star_handlers_registry
            if _under(h.handler_module_path, pkg_name)
        ]

        record = {
            "dir": dirname,
            "name": proxy.name,
            "module": mod_name,
            "package": pkg_name,
            "instance": instance,
            "metadata": proxy,
        }
        self._subplugins.append(record)
        logger.info(
            f"[her-suite] 已载入子插件 {proxy.name}（{dirname}），"
            f"handlers={len(proxy.star_handler_full_names)}"
        )
        return record

    # ------------------------------------------------------------------ 绑定
    def _bind_handlers(self, pkg_name: str, instance: Star) -> None:
        for handler in list(star_handlers_registry):
            if not _under(handler.handler_module_path, pkg_name):
                continue
            raw = (
                handler.handler.func
                if isinstance(handler.handler, functools.partial)
                else handler.handler
            )
            handler.handler = raw
            handler.handler = functools.partial(raw, instance)

    def _bind_llm_tools(self, pkg_name: str, mod_name: str, instance: Star) -> None:
        for tool in _iter_function_tools():
            fn = getattr(tool, "handler", None)
            if fn is None:
                continue
            module_path = getattr(tool, "handler_module_path", None) or getattr(
                fn, "__module__", None
            )
            if not _under(module_path, pkg_name):
                continue
            raw = fn.func if isinstance(fn, functools.partial) else fn
            tool.handler_module_path = mod_name
            tool.handler = raw
            tool.handler = functools.partial(raw, instance)

    def _rollback(self, dirname: str) -> None:
        pkg_name = f"{__package__}.vendored.{dirname}"
        for key in list(star_map):
            if _under(key, pkg_name):
                md = star_map.pop(key, None)
                if md is not None:
                    star_registry[:] = [m for m in star_registry if m is not md]
        for handler in list(star_handlers_registry):
            if _under(handler.handler_module_path, pkg_name):
                star_handlers_registry.remove(handler)
        for tool in list(getattr(llm_tools, "func_list", [])):
            if _under(getattr(tool, "handler_module_path", None), pkg_name):
                llm_tools.func_list.remove(tool)
        for key in list(sys.modules):
            if _under(key, pkg_name):
                sys.modules.pop(key, None)

    # ------------------------------------------------------------------ 生命周期
    async def initialize(self) -> None:
        """由 AstrBot 在所有插件扫描后调用；逐个调用子插件的 initialize()。"""
        if self._cfg("install_skills", True):
            self._install_skills()
        for record in self._subplugins:
            instance = record["instance"]
            init = getattr(instance, "initialize", None)
            if callable(init):
                try:
                    await init()
                except Exception as exc:
                    logger.error(
                        f"[her-suite] 子插件 {record['name']} initialize 失败：{exc}\n"
                        + traceback.format_exc()
                    )

    def _install_skills(self) -> None:
        if not SKILLS_DIR.is_dir():
            return
        target_root = Path(get_astrbot_data_path()) / "skills"
        try:
            target_root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            logger.warning(f"[her-suite] 技能目录不可写：{exc}")
            return
        for skill_dir in sorted(SKILLS_DIR.iterdir()):
            if not skill_dir.is_dir():
                continue
            target = target_root / skill_dir.name
            if target.exists():
                continue
            try:
                shutil.copytree(skill_dir, target)
                logger.info(f"[her-suite] 已安装技能 {skill_dir.name} -> {target}")
            except Exception as exc:
                logger.warning(f"[her-suite] 安装技能 {skill_dir.name} 失败：{exc}")

    async def terminate(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        try:
            uninstall_media_compat()
        except Exception:
            pass
        for record in reversed(self._subplugins):
            instance = record["instance"]
            term = getattr(instance, "terminate", None)
            if callable(term):
                try:
                    result = term()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as exc:
                    logger.error(
                        f"[her-suite] 子插件 {record['name']} terminate 失败：{exc}\n"
                        + traceback.format_exc()
                    )
        for record in self._subplugins:
            md = record["metadata"]
            try:
                md.activated = False
            except Exception:
                pass
        self._subplugins.clear()

    # ------------------------------------------------------------------ 自查
    def status(self) -> dict[str, Any]:
        """给外部脚本/管理面板查看的加载状态。"""
        disabled = self._disabled_plugins()
        loaded = {r["dir"] for r in self._subplugins}
        return {
            "suite": SUITE_NAME,
            "loaded": sorted(loaded),
            "disabled": sorted(disabled),
            "errors": list(self._load_errors),
            "subplugins": [
                {
                    "dir": r["dir"],
                    "name": r["name"],
                    "handlers": len(r["metadata"].star_handler_full_names or []),
                }
                for r in self._subplugins
            ],
        }
