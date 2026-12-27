"""系統音量（osapi.audio 的 macOS 實作）：AppleScript。"""
import re
from typing import Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run

_VOLUME_SETTINGS_RE = re.compile(r"output volume:(\d+)\b.*output muted:(true|false)")


def read_volume() -> Tuple[Optional[int], bool, str]:
    """輸出裝置沒有系統音量（HDMI、部分藍牙）時會讀到 missing value"""
    ok, out = _run(["osascript", "-e", "get volume settings"], EXTERNAL_TIMEOUT_S)
    if not ok:
        return None, False, f"讀取音量失敗（{out}）"
    m = _VOLUME_SETTINGS_RE.search(out)
    if m is None:
        return None, False, "這個輸出裝置沒有系統音量控制，讀不到目前的音量"
    return int(m[1]), m[2] == "true", ""


def set_volume(level: Optional[int], mute: Optional[bool]) -> Tuple[bool, str]:
    lines = [f"set volume output volume {level}"] if level is not None else []
    if mute is not None:
        lines.append(f"set volume output muted {'true' if mute else 'false'}")
    ok, err = _run(["osascript", "-e", "\n".join(lines)], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err
