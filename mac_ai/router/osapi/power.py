"""睡眠、鎖定、防止睡眠。回 (成功?, 說明)：失敗是原因，成功是補充。"""
from typing import Tuple

from mac_ai import config


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import power
    else:
        from mac_ai.router.macos import power
    return power


def sleep() -> Tuple[bool, str]:
    return _impl().sleep()


def lock() -> Tuple[bool, str]:
    return _impl().lock()


def start_awake(seconds: int) -> Tuple[bool, str]:
    """背景保持清醒 seconds 秒（螢幕與系統都不睡）；時間到或助手結束就恢復。先呼叫 stop_awake 結束舊的"""
    return _impl().start_awake(seconds)


def stop_awake() -> bool:
    """提前恢復自動睡眠；原本有在防止睡眠回 True"""
    return _impl().stop_awake()
