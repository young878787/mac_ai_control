"""螢幕亮度與深色模式。回 (成功?, 說明)：失敗是原因，成功是補充。"""
from typing import Optional, Tuple

from mac_ai import config


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import display
    else:
        from mac_ai.router.macos import display
    return display


def change_brightness(direction: str, steps: int) -> Tuple[bool, str]:
    """調亮（up）或調暗 steps 格；一格是全範圍的 1/16"""
    return _impl().change_brightness(direction, steps)


def set_dark_mode(on: Optional[bool]) -> Tuple[bool, str]:
    """開關深色模式；None＝切換"""
    return _impl().set_dark_mode(on)
