"""把 GIF 图片在发给视觉模型前换成第一帧 PNG。

背景：云端小鱼用的智谱视觉模型（glm-4v-flash）会拒收 GIF，返回
400「图片输入格式/解析错误」；QQ 群里发的大多数表情都是 GIF。
这里在 OpenAI 兼容 Provider 的图片转 data URL 那一步统一把 image/gif
换成首帧 PNG，其他格式原样返回。PIL 不可用或转换失败时退回原结果，
不影响正常流程。
"""

from __future__ import annotations

import base64
import io
from typing import Any

_PATCH_MARK = "_her_suite_gif_compat"
_INSTALLED_CLS: Any = None
_INSTALLED_ORIGINAL: Any = None


def gif_data_url_to_png(data_url: str) -> str | None:
    """把 data:image/gif 的 data URL 转成首帧 PNG 的 data URL；不是 GIF 或失败时返回 None。"""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/gif"):
        return None
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        _, b64 = data_url.split(",", 1)
        raw = base64.b64decode(b64)
        with Image.open(io.BytesIO(raw)) as image:
            image.seek(0)
            frame = image.convert("RGBA")
            out = io.BytesIO()
            frame.save(out, format="PNG")
        return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    except Exception:
        return None


def install_media_compat(logger: Any = None) -> bool:
    """给 OpenAI 兼容 Provider 装 GIF→PNG 首帧补丁；已装过返回 True。"""
    global _INSTALLED_CLS, _INSTALLED_ORIGINAL
    try:
        from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
    except Exception:
        return False

    current = ProviderOpenAIOfficial._image_ref_to_data_url
    if getattr(current, _PATCH_MARK, False):
        return True

    original = current

    async def _patched_image_ref_to_data_url(self, image_ref, *, mode="safe"):
        data_url = await original(self, image_ref, mode=mode)
        if isinstance(data_url, str) and data_url.startswith("data:image/gif"):
            converted = gif_data_url_to_png(data_url)
            if converted is not None:
                return converted
        return data_url

    setattr(_patched_image_ref_to_data_url, _PATCH_MARK, True)
    ProviderOpenAIOfficial._image_ref_to_data_url = _patched_image_ref_to_data_url
    _INSTALLED_CLS = ProviderOpenAIOfficial
    _INSTALLED_ORIGINAL = original
    if logger is not None:
        try:
            logger.info("[her-suite] 已启用 GIF 图片转首帧 PNG（视觉兼容）")
        except Exception:
            pass
    return True


def uninstall_media_compat() -> None:
    """卸载补丁，恢复 Provider 原方法（仅当当前仍是本补丁时）。"""
    global _INSTALLED_CLS, _INSTALLED_ORIGINAL
    if _INSTALLED_CLS is None or _INSTALLED_ORIGINAL is None:
        return
    current = getattr(_INSTALLED_CLS, "_image_ref_to_data_url", None)
    if getattr(current, _PATCH_MARK, False):
        _INSTALLED_CLS._image_ref_to_data_url = _INSTALLED_ORIGINAL
    _INSTALLED_CLS = None
    _INSTALLED_ORIGINAL = None
