"""對前景 App 執行常用功能（osapi.uia 的 macOS 實作）：底層是 native.py 的輔助使用 API。"""
from typing import Callable, Tuple

from mac_ai.config import POLL_TIMEOUT_S
from mac_ai.router.macos import native
from mac_ai.router.macos.proc import _run
from mac_ai.router.text.context import FrontContext


def run_binding(front: FrontContext, binding: dict, still_front: Callable[[], bool]) -> Tuple[str, str]:
    """依詞庫規格對前景 App 的行程直接下指令（不經過鍵盤與輸入法）"""
    b = binding
    if not front.pid:
        return "error", "沒有行程編號"
    if "window" in b:
        return native.window_op(front.pid, b["window"]), "視窗"
    if "path" in b:
        return native.press_menu(front.pid, path=b["path"])[0], "選單"
    if "button" in b:
        return native.press_button(front.pid, b["button"]), "按鈕"
    if "script" in b:  # App 自己的指令（Music、Spotify 的 playpause／pause／play）；指令字只來自詞庫
        ok, _ = _run(["osascript", "-e", f'tell application "{front.app}" to {b["script"]}'], POLL_TIMEOUT_S)
        return ("ok" if ok else "error"), "App 指令"
    if "char" in b:  # 有快捷鍵的功能：按 App 自己的選單項目（依快捷鍵找，和介面語言無關）
        status, _ = native.press_menu(front.pid, b["char"], b.get("mods", []))
        if status != "missing":
            return status, "選單"
    # 沒有對應選單項目（翻頁鍵、⌘↑）才送按鍵：會經過輸入法，所以詞庫只放 ⌘ 組合鍵與翻頁鍵；送之前確認前景沒變
    if not still_front():
        return "front_changed", "按鍵"
    return native.post_key(b["code"], b.get("mods", [])), "按鍵"
