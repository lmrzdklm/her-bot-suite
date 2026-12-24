# -*- coding: utf-8 -*-
"""AstrNa 身份资料桥：只读复用其群成员资料查询，写进长程记忆花名册。

AstrNa 是套件里的兄弟子插件，加载后其模块在 sys.modules 里；这里按后缀
找到 ``identity_metadata`` 模块，调用它的 ``fetch_group_member_profile``，
不注册额外 LLM 工具、不改 AstrNa 的数据。AstrNa 未加载时静默返回 None。
"""
from __future__ import annotations

import sys
from typing import Any

from astrbot.api import logger

_MODULE_SUFFIX = "astrbot_plugin_AstrNa.astrna.modules.identity_metadata"


def _identity_module() -> Any | None:
    for name, module in list(sys.modules.items()):
        if module is not None and name.endswith(_MODULE_SUFFIX):
            return module
    return None


def available() -> bool:
    module = _identity_module()
    return bool(module is not None and callable(getattr(module, "fetch_group_member_profile", None)))


async def fetch_profile(event: Any, qq: str) -> dict[str, Any] | None:
    """查某个 QQ 的群名片/昵称/群身份/生日；不可用或失败返回 None。"""
    module = _identity_module()
    if module is None:
        return None
    fetcher = getattr(module, "fetch_group_member_profile", None)
    if not callable(fetcher):
        return None
    try:
        profile = await fetcher(event, user_id=str(qq), logger=logger)
    except Exception as error:  # noqa: BLE001 - 桥接失败不能影响记忆主流程
        logger.debug("长程记忆：AstrNa 群资料查询失败：%s", str(error)[:120])
        return None
    return profile if isinstance(profile, dict) and len(profile) > 1 else None
