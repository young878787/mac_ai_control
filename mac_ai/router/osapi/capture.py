"""截圖：挑要截的視窗、截下來、縮小、轉 JPEG。只在背景 Agent 看畫面時呼叫。"""
from pathlib import Path
from typing import Callable, Optional, Tuple

from mac_ai import config
from mac_ai.router.text.context import ShotWindow


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import capture
    else:
        from mac_ai.router.macos import capture
    return capture


def loading_probe(browser: Optional[str]) -> Optional[Callable[[], bool]]:
    """問「網頁還在載入嗎」的函式；這個瀏覽器查不到時回 None（呼叫端改成固定等待）"""
    return _impl().loading_probe(browser)


def pick(scope: str, browser: Optional[str]) -> Tuple[Optional[ShotWindow], str]:
    """要截哪個視窗。scope：page＝說到頁面、screen＝明說螢幕或畫面、空字串＝都沒說；browser 是這次指令剛開的瀏覽器，有的話只找它。
    回 (視窗, 不能截的原因)；兩個都是空的＝截整個主螢幕"""
    return _impl().pick(scope, browser)


def take(window: Optional[ShotWindow], path: Path) -> Tuple[bool, str, Optional[ShotWindow]]:
    """截視窗（None＝整個主螢幕）存到 path。回 (成功?, 失敗原因, 實際截到的視窗)。
    視窗截不到時，macOS 退回整個主螢幕；Windows 回失敗，不把整個桌面送出去"""
    return _impl().take(window, path)


def shrink(source: Path, target: Path, max_px: int) -> Tuple[bool, str]:
    """縮到長邊 max_px。回 (成功?, 失敗原因)"""
    return _impl().shrink(source, target, max_px)


def to_jpeg(source: Path, target: Path, quality: int) -> bool:
    return _impl().to_jpeg(source, target, quality)
