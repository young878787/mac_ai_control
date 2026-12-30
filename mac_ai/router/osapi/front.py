"""前景視窗：最前面的 App、瀏覽器目前分頁的網站。讀不到一律回空值，不猜。只在執行階段呼叫。"""
from typing import Callable, Optional

from mac_ai import config
from mac_ai.router.text.context import FrontContext


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import front
    else:
        from mac_ai.router.macos import front
    return front


def read_front() -> Optional[FrontContext]:
    """最前面的 App；讀不到、逾時回 None。最前面是桌面角色自己時，macOS 回 None，Windows 回它後面的 App（ADR 0050）"""
    return _impl().read_front()


def read_host(app: str) -> str:
    """前景瀏覽器目前分頁的 host；不支援的瀏覽器、讀不到都回空字串"""
    return _impl().read_host(app)


def use_yield(ask: Callable[[], None]) -> None:
    """登記「請桌面角色把鍵盤焦點還給使用者的 App」的做法；只有 Windows 送按鍵前會用到"""
    _impl().use_yield(ask)
