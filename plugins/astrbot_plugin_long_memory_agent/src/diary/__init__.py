"""日记插件的纯逻辑部分：档位、存储、模糊视图、召回、结算、消息缓存。"""

from .store import DiaryStore, Entry

__all__ = ["DiaryStore", "Entry"]
