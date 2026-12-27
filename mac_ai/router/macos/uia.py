"""對前景 App 執行常用功能、瀏覽器分頁操作（osapi.uia 的 macOS 實作）：底層是 native.py 的輔助使用 API 與 osascript。"""
from typing import Callable, Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S, POLL_TIMEOUT_S
from mac_ai.router.macos.base import native
from mac_ai.router.macos.front import TAB_BROWSERS
from mac_ai.router.macos.base.proc import _run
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
        status = native.press_button(front.pid, b["button"])
        if status == "missing" and b.get("done_when") and native.button_label(front.pid, b["done_when"]):
            return "already", "按鈕"  # 要暫停而畫面上是『播放』：已經是目標狀態，不動作
        return status, "按鈕"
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


# ---------- 瀏覽器分頁 ----------
_FRONT_AND_RUNNING_SCRIPT = (
    "set AppleScript's text item delimiters to \",\"\n"
    'tell application "System Events"\n'
    "set frontName to name of first application process whose frontmost is true\n"
    "set appNames to (name of every application process whose background only is false) as text\n"
    "end tell\n"
    "return frontName & linefeed & appNames"
)
_SAFARI_TAB_STEP = (
    'tell application "Safari"\ntell front window\n{body}\nend tell\nend tell'
)
_CHROME_TAB_STEP = (
    'tell application "Google Chrome"\ntell front window\n{body}\nend tell\nend tell'
)
_TAB_SCRIPTS = {
    "Safari": {
        "new": (
            'tell application "Safari"\nactivate\nif (count of windows) = 0 then\nmake new document\nelse\n'
            "tell front window to set current tab to (make new tab)\nend if\nend tell"
        ),
        "close": 'tell application "Safari" to close current tab of front window',
        "reload": 'tell application "Safari" to set URL of current tab of front window to (URL of current tab of front window)',
        "next": _SAFARI_TAB_STEP.format(body="set n to count of tabs\nset i to index of current tab\nset current tab to tab (i mod n + 1)"),
        "previous": _SAFARI_TAB_STEP.format(body="set n to count of tabs\nset i to index of current tab\nset current tab to tab ((i - 2 + n) mod n + 1)"),
    },
    "Google Chrome": {
        "new": (
            'tell application "Google Chrome"\nactivate\nif (count of windows) = 0 then\nmake new window\nelse\n'
            "tell front window\nmake new tab\nset active tab index to (count of tabs)\nend tell\nend if\nend tell"
        ),
        "close": 'tell application "Google Chrome" to close active tab of front window',
        "reload": 'tell application "Google Chrome" to reload active tab of front window',
        "next": _CHROME_TAB_STEP.format(body="set active tab index to (active tab index mod (count of tabs)) + 1"),
        "previous": _CHROME_TAB_STEP.format(body="set active tab index to ((active tab index - 2 + (count of tabs)) mod (count of tabs)) + 1"),
    },
}


def _pick_tab_browser(hint: Optional[str]) -> Tuple[Optional[str], str]:
    """決定要操作哪個瀏覽器：hint（這次指令剛開的瀏覽器）→ 最前景的瀏覽器 → 正在執行的瀏覽器。
    回傳 (瀏覽器名稱或 None, 查詢失敗的原因)"""
    if hint in TAB_BROWSERS:
        return hint, ""
    ok, out = _run(["osascript", "-e", _FRONT_AND_RUNNING_SCRIPT], POLL_TIMEOUT_S)
    if not ok:
        return None, out
    lines = out.splitlines()
    front = lines[0].strip() if lines else ""
    if front in TAB_BROWSERS:
        return front, ""
    running = [n.strip() for n in lines[1].split(",")] if len(lines) > 1 else []
    return next((b for b in TAB_BROWSERS if b in running), None), ""


def browser_tab(action: str, hint: Optional[str]) -> Tuple[str, str, str]:
    target, err = _pick_tab_browser(hint)
    if target is None:
        return "no_browser", "", err
    ok, err = _run(["osascript", "-e", _TAB_SCRIPTS[target][action]], EXTERNAL_TIMEOUT_S)
    return ("ok", target, "") if ok else ("error", target, err)
