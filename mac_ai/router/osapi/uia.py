"""對前景 App 執行一個常用功能（詞庫 app_shortcuts 的綁定）：視窗操作、App 自己的元件或指令、白名單內的按鍵。"""
from typing import Callable, Tuple

from mac_ai import config
from mac_ai.router.text.context import FrontContext


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import uia
    else:
        from mac_ai.router.macos import uia
    return uia


def run_binding(front: FrontContext, binding: dict, still_front: Callable[[], bool]) -> Tuple[str, str]:
    """→ (狀態, 做法)。狀態 ok／missing（找不到視窗、選單項目或按鈕）／disabled（選單項目停用）／error／front_changed；
    Windows 另有 elevated（目標權限較高）／ime（注音會攔走按鍵）／held（使用者按著修飾鍵）／old_version（這個版本還沒有這個快捷鍵）／still_open（要求關閉後視窗還在）。
    still_front：重讀前景，確認還是同一個 App、同一個視窗"""
    return _impl().run_binding(front, binding, still_front)
