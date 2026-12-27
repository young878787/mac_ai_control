"""睡眠、鎖定、防止睡眠（osapi.power 的 macOS 實作）。"""
import os
import subprocess
from typing import Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run

_awake: Optional[subprocess.Popen] = None  # 目前的 caffeinate；command_worker 單執行緒，不用鎖


def sleep() -> Tuple[bool, str]:
    ok, err = _run(["pmset", "sleepnow"], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def lock() -> Tuple[bool, str]:
    script = 'tell application "System Events" to keystroke "q" using {control down, command down}'
    ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def _spawn_caffeinate(seconds: int) -> subprocess.Popen:
    """背景執行 caffeinate（不卡 command_worker）：-d 螢幕、-i 系統都不睡，-t 秒數後自己結束，-w 助手結束時一起結束"""
    return subprocess.Popen(["caffeinate", "-d", "-i", "-t", str(seconds), "-w", str(os.getpid())],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_awake(seconds: int) -> Tuple[bool, str]:
    global _awake
    try:
        _awake = _spawn_caffeinate(seconds)
    except OSError as e:
        return False, str(e)
    return True, ""


def stop_awake() -> bool:
    """結束目前的 caffeinate；原本有在跑回 True"""
    global _awake
    proc, _awake = _awake, None
    if proc is None or proc.poll() is not None:
        return False
    proc.terminate()
    try:
        proc.wait(timeout=EXTERNAL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
    return True
