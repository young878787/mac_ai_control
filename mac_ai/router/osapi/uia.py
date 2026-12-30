"""對前景 App 執行一個常用功能（詞庫 app_shortcuts 的綁定）：視窗操作、App 自己的元件或指令、白名單內的按鍵；瀏覽器分頁操作。"""
from typing import Callable, Optional, Tuple

from mac_ai import config
from mac_ai.router.text.context import FrontContext


BLOCKED = {  # 沒有動作或沒有完成的原因 → 回報文字（狀態見 run_binding）
    "front_changed": "❌ 最前面的 App 已經不是 {app}，沒有執行「{label}」",
    "no_focus": "⚠️ 沒辦法把焦點切回 {app}，沒有執行「{label}」，請先點一下它的視窗再試一次",
    "elevated": "⚠️ {app} 的權限比助手高（以系統管理員執行），助手不能操作，沒有執行「{label}」",
    "ime": "⚠️ 注音輸入法會攔走這個按鍵，請先切換成英數，沒有執行「{label}」",
    "old_version": "⚠️ 這個版本的 {app} 沒有可確認的快捷鍵，沒有執行「{label}」",
    "held": "⚠️ 你正按著鍵盤上的修飾鍵，沒有執行「{label}」",
    "still_open": "⚠️ 已請 {app} 關閉視窗，但視窗還開著，可能在等你決定要不要存檔",
}


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import uia
    else:
        from mac_ai.router.macos import uia
    return uia


def run_binding(front: FrontContext, binding: dict, still_front: Callable[[], bool]) -> Tuple[str, str]:
    """→ (狀態, 做法)。狀態 ok／missing（找不到視窗、選單項目或按鈕）／disabled（選單項目停用）／already（已經是目標狀態，沒有動作）／error／front_changed；
    Windows 另有 no_focus（使用者正在助手自己的視窗打字，焦點交不出去）／elevated（目標權限較高）／ime（注音會攔走按鍵）／held（使用者按著修飾鍵）／old_version（這個版本還沒有這個快捷鍵）／still_open（要求關閉後視窗還在）。
    still_front：重讀前景，確認還是同一個 App、同一個視窗"""
    return _impl().run_binding(front, binding, still_front)


def browser_tab(action: str, hint: Optional[str]) -> Tuple[str, str, str]:
    """分頁操作（new／close／reload／next／previous）→ (狀態, 瀏覽器, 失敗原因)。hint＝同一句剛開的瀏覽器。
    狀態 ok／no_browser（沒有開著的瀏覽器）／error；Windows 只能操作最前面的瀏覽器，另有 not_front 與 run_binding 的狀態"""
    return _impl().browser_tab(action, hint)
