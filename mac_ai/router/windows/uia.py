"""對前景 App 執行常用功能、瀏覽器分頁操作（osapi.uia 的 Windows 實作）：視窗操作與白名單按鍵。
SendInput 送給「當下最前面的視窗」，而且被擋下也不會回報，所以送之前逐項確認：前景沒變、權限不比助手高、
使用者沒按著修飾鍵、注音不會攔走。任何一項不確定就不送。"""
import ctypes
import functools
import re
from ctypes import wintypes
from typing import Callable, List, Optional, Sequence, Tuple

from mac_ai.router.text.context import FrontContext
from mac_ai.router.windows import front as win

_BROWSER_WAIT_S = 3.0  # 同一句剛開的瀏覽器：最多等這麼久讓它到最前面
_CLOSE_WAIT_S = 1.0  # 要求關閉後最多等這麼久；還在就回報，不說已經關好
# 按鍵白名單（ADR 0044）：表裡沒有的鍵（Delete、Alt+F4、Win、單獨的字母…）一律不送
_MODS = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12}
_CTRL_KEYS = {**{c: ord(c) for c in "ABCDEFGHIJKLMNOPRSTUVWXYZ"}, "=": 0xBB, "-": 0xBD, "`": 0xC0, "home": 0x24, "tab": 0x09}  # 沒有 Q：很多 App 用 Ctrl+Q 結束程式
_ALT_KEYS = {"left": 0x25, "right": 0x27}
_PLAIN_KEYS = {"pageup": 0x21, "pagedown": 0x22, "F11": 0x7A}
_EXTENDED = {0x21, 0x22, 0x24, 0x25, 0x27}  # 方向、翻頁、Home：不標成延伸鍵會變成數字鍵盤的鍵
_IME_KEYS = {"`"}  # 注音開著時會被輸入法當成打字
_HELD_KEYS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift、Ctrl、Alt、左右 Win
_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP, _INPUT_KEYBOARD = 0x1, 0x2, 1
_TOKEN_QUERY, _TOKEN_INTEGRITY_LEVEL, _PROCESS_QUERY_LIMITED_INFORMATION = 0x8, 25, 0x1000
_WM_IME_CONTROL, _IMC_GETCONVERSIONMODE, _IMC_GETOPENSTATUS = 0x283, 0x1, 0x5
_IME_CMODE_NATIVE, _SMTO_ABORTIFHUNG, _IME_TIMEOUT_MS = 0x1, 0x2, 100
_CJK_LANGS = {0x04, 0x11, 0x12}  # 中、日、韓：鍵盤配置帶輸入法
_PACKAGE_VERSION_RE = re.compile(r"_(\d+(?:\.\d+)+)_")  # 商店 App 的安裝資料夾：Microsoft.WindowsTerminal_1.25.3551.0_x64__…


class _KeyInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _MouseInput(ctypes.Structure):  # 只用來讓 INPUT 的大小正確（union 取最大的成員）
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _InputUnion(ctypes.Union):
    _fields_ = [("key", _KeyInput), ("mouse", _MouseInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]


@functools.lru_cache(maxsize=None)
def _user32():
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.SendInput.argtypes, lib.SendInput.restype = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int], wintypes.UINT
    lib.GetAsyncKeyState.argtypes, lib.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
    lib.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    lib.GetWindowThreadProcessId.argtypes, lib.GetWindowThreadProcessId.restype = [wintypes.HWND, ctypes.c_void_p], wintypes.DWORD
    lib.GetKeyboardLayout.argtypes, lib.GetKeyboardLayout.restype = [wintypes.DWORD], ctypes.c_size_t
    lib.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    lib.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    return lib


@functools.lru_cache(maxsize=None)
def _imm32():
    lib = ctypes.WinDLL("imm32")
    lib.ImmGetDefaultIMEWnd.argtypes, lib.ImmGetDefaultIMEWnd.restype = [wintypes.HWND], wintypes.HWND
    return lib


@functools.lru_cache(maxsize=None)
def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.OpenProcess.argtypes, lib.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    return lib


@functools.lru_cache(maxsize=None)
def _advapi32():
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    lib.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    lib.GetSidSubAuthorityCount.argtypes, lib.GetSidSubAuthorityCount.restype = [ctypes.c_void_p], ctypes.POINTER(ctypes.c_ubyte)
    lib.GetSidSubAuthority.argtypes, lib.GetSidSubAuthority.restype = [ctypes.c_void_p, wintypes.DWORD], ctypes.POINTER(wintypes.DWORD)
    return lib


# ---------- 送鍵前的確認 ----------
def _integrity(pid: int) -> Optional[int]:
    """行程的完整性等級（一般 0x2000、系統管理員 0x3000）；讀不到回 None"""
    k, a, token = _kernel32(), _advapi32(), wintypes.HANDLE()
    process = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        if not a.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            buf, size = ctypes.create_string_buffer(128), wintypes.DWORD()
            if not a.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buf, len(buf), ctypes.byref(size)):
                return None
            sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            return a.GetSidSubAuthority(sid, a.GetSidSubAuthorityCount(sid)[0] - 1)[0]
        finally:
            k.CloseHandle(token)
    finally:
        k.CloseHandle(process)


def _elevated(pid: int) -> bool:
    """目標的權限比助手高，或讀不到（多半就是因為比較高）"""
    own, target = _integrity(_own_pid()), _integrity(pid)
    return own is None or target is None or target > own


def _own_pid() -> int:
    return _kernel32().GetCurrentProcessId()


def _ime_grabs(hwnd: int) -> bool:
    """目標視窗的輸入法正在打中文（會把字元鍵攔走）；讀不到就當成會"""
    u = _user32()
    if u.GetKeyboardLayout(u.GetWindowThreadProcessId(hwnd, None)) & 0x3FF not in _CJK_LANGS:
        return False
    ime = _imm32().ImmGetDefaultIMEWnd(hwnd)

    def ask(what: int) -> Optional[int]:
        out = ctypes.c_size_t()
        ok = ime and u.SendMessageTimeoutW(ime, _WM_IME_CONTROL, what, 0, _SMTO_ABORTIFHUNG, _IME_TIMEOUT_MS, ctypes.byref(out))
        return out.value if ok else None
    opened, mode = ask(_IMC_GETOPENSTATUS), ask(_IMC_GETCONVERSIONMODE)
    return opened is None or mode is None or bool(opened and mode & _IME_CMODE_NATIVE)


def _new_enough(pid: int, minimum: str) -> bool:
    """商店 App 的版本（從安裝路徑看）不低於 minimum；看不出版本就當成不是"""
    found = _PACKAGE_VERSION_RE.search(win.exe_path(pid))
    return found is not None and [int(n) for n in found[1].split(".")] >= [int(n) for n in minimum.split(".")]


# ---------- 送鍵 ----------
def _codes(keys: Sequence[str]) -> Optional[List[int]]:
    """按鍵名稱 → 虛擬鍵碼（修飾鍵在前）；不在白名單回 None"""
    if not keys:
        return None
    mods, key = tuple(keys[:-1]), keys[-1]
    table = {(): _PLAIN_KEYS, ("ctrl",): _CTRL_KEYS, ("ctrl", "shift"): _CTRL_KEYS, ("alt",): _ALT_KEYS}.get(mods, {})
    return [*(_MODS[m] for m in mods), table[key]] if key in table else None


def _event(vk: int, up: bool) -> _Input:
    flags = (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0) | (_KEYEVENTF_KEYUP if up else 0)
    return _Input(_INPUT_KEYBOARD, _InputUnion(key=_KeyInput(vk, _user32().MapVirtualKeyW(vk, 0), flags, 0, 0)))


def _send(events: List[_Input]) -> bool:
    return _user32().SendInput(len(events), (_Input * len(events))(*events), ctypes.sizeof(_Input)) == len(events)


def _press(front: FrontContext, binding: dict, still_front: Callable[[], bool]) -> str:
    keys = binding.get("keys", [])
    codes = _codes(keys)
    if codes is None:
        return "error"
    if "min_version" in binding and not _new_enough(front.pid, binding["min_version"]):
        return "old_version"
    if not win.reach(front.window):
        return "no_focus"
    if any(_user32().GetAsyncKeyState(vk) & 0x8000 for vk in _HELD_KEYS):
        return "held"  # 會和使用者按著的鍵組成別的快捷鍵
    if keys[-1] in _IME_KEYS and _ime_grabs(front.window):
        return "ime"
    ups = [_event(vk, True) for vk in reversed(codes)]
    downs = [_event(vk, False) for vk in codes]
    if not still_front() or not win.is_front(front.window):  # 放在最後：離送出越近越好
        return "front_changed"
    if _send(downs + ups):
        return "ok"
    _send(ups)  # 只送進一部分：把鍵放開，不留下卡住的修飾鍵
    return "error"


def _window_op(front: FrontContext, op: str, still_front: Callable[[], bool]) -> str:
    if op not in ("close", "minimize"):
        return "error"
    if not still_front():
        return "front_changed"
    if op == "minimize":
        return "ok" if win.minimize(front.window) else "error"
    if win.request_close(front.window):
        return "error"
    return "ok" if win.wait_until(lambda: not win.is_open(front.window), _CLOSE_WAIT_S) else "still_open"


def run_binding(front: FrontContext, binding: dict, still_front: Callable[[], bool]) -> Tuple[str, str]:
    method = "視窗" if "window" in binding else "按鍵"
    try:
        if not front.window:
            return "error", "沒有視窗編號"
        if _elevated(front.pid):
            return "elevated", method
        if "window" in binding:
            return _window_op(front, binding["window"], still_front), method
        return _press(front, binding, still_front), method
    except OSError:
        return "error", method


# ---------- 瀏覽器分頁 ----------
_TAB_KEYS = {"new": ["ctrl", "T"], "close": ["ctrl", "W"], "reload": ["ctrl", "R"], "next": ["ctrl", "tab"], "previous": ["ctrl", "shift", "tab"]}


def browser_tab(action: str, hint: Optional[str]) -> Tuple[str, str, str]:
    """只操作最前面的瀏覽器：按鍵送不到背景視窗，也不替使用者切換視窗"""
    def is_target(f: Optional[FrontContext]) -> bool:
        return f is not None and f.app in win.BROWSERS and (hint is None or f.app == hint)
    if hint is not None:
        win.wait_until(lambda: is_target(win.read_front()), _BROWSER_WAIT_S)
    front = win.read_front()
    if front is None or not is_target(front):
        return "not_front", hint or "", ""

    def still_front() -> bool:
        now = win.read_front()
        return now is not None and (now.pid, now.window) == (front.pid, front.window)
    status, method = run_binding(front, {"keys": _TAB_KEYS[action]}, still_front)
    return status, front.app, method
