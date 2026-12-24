"""图片消息回复时的提示词拼装（纯函数，便于单测）。"""

from __future__ import annotations

IMAGE_CAPTION_NOTE = (
    "当前消息是图片或表情，内容已转述在 image_description 里，"
    "请直接基于它回应；不要说你只看见链接或看不到图。"
)
IMAGE_ATTACHED_NOTE = "本次消息附带图片，已直接提供给你查看。"
IMAGE_UNSEEN_NOTE = (
    "当前消息是图片或表情，你看不到它的内容。除非最近对话强烈需要回应，"
    "否则选择 ignore 或 reaction（emoji_id 必须在白名单内）。"
)


def image_only_note(description: str, image_urls: list[str] | tuple[str, ...] | None = None) -> str:
    """图片消息给回复模型的提示：有转述就让它直接看图说话，别再喊看不见。"""
    if str(description or "").strip():
        return IMAGE_CAPTION_NOTE
    if image_urls:
        return IMAGE_ATTACHED_NOTE
    return IMAGE_UNSEEN_NOTE


def strip_image_note_label(text: str) -> str:
    """去掉派生记忆里的 [图片]/[表情包] 标签，留下描述正文。"""
    value = str(text or "").strip()
    for prefix in ("[表情包]", "[图片]"):
        if value.startswith(prefix):
            return value[len(prefix):].strip()
    return value
