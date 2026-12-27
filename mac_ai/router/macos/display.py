"""螢幕亮度與深色模式（osapi.display 的 macOS 實作）：AppleScript。"""
from typing import Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run


def change_brightness(direction: str, steps: int) -> Tuple[bool, str]:
    """模擬亮度鍵（key code 144＝調亮、145＝調暗）"""
    key_code = 144 if direction == "up" else 145
    script = f'tell application "System Events" to repeat {steps} times\nkey code {key_code}\ndelay 0.05\nend repeat'
    ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def set_dark_mode(on: Optional[bool]) -> Tuple[bool, str]:
    value = "not dark mode" if on is None else "true" if on else "false"
    script = f'tell application "System Events" to tell appearance preferences to set dark mode to {value}'
    ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err
