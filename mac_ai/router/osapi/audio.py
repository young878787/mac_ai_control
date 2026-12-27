"""系統音量。"""
from typing import Optional, Tuple

from mac_ai import config


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import audio
    else:
        from mac_ai.router.macos import audio
    return audio


def read_volume() -> Tuple[Optional[int], bool, str]:
    """(音量 0～100, 靜音?, 失敗原因)；讀不到時音量是 None"""
    return _impl().read_volume()


def set_volume(level: Optional[int], mute: Optional[bool]) -> Tuple[bool, str]:
    """設定音量（0～100）與靜音，None＝不動。回 (成功?, 失敗原因)"""
    return _impl().set_volume(level, mute)
