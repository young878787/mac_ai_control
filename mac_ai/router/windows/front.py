"""前景視窗與視窗列舉（osapi.front 的 Windows 實作）。其他 windows 模組共用這裡的視窗資料與 COM 初始化。
標準名稱只給路由用；執行檔、視窗編號（HWND）只留在這一層。只在執行階段呼叫，讀不到一律回空值、不猜。"""
import contextlib
import ctypes
import functools
import ntpath
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from mac_ai.config import CONTEXT_TIMEOUT_S, ROOT
from mac_ai.router.text.context import FrontContext, parse_host
from mac_ai.router.text.lexicon import APP_KIND, WINDOWS_APPS

try:
    from _ctypes import COMError  # 不是 OSError 的子類別，要另外接
except ImportError:  # 只有 Windows 的 Python 有；其他平台只在離線測試 import 本模組
    class COMError(Exception):
        pass

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DWMWA_CLOAKED = 14
_GW_OWNER = 4
_SW_MINIMIZE, _SW_RESTORE = 6, 9
_WM_CLOSE = 0x0010
_ERROR_ACCESS_DENIED = 5
_ACTIVATE_WAIT_S = 0.3  # 切到前景後最多等這麼久確認
_YIELD_WAIT_S = 0.5  # 請桌面角色讓出焦點後最多等這麼久
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW, _WS_EX_TOPMOST = 0x80, 0x8
_STORE_HOST = "applicationframehost.exe"  # 商店 App 的外框程序；真正的程序在 CoreWindow 子視窗
_CORE_WINDOW = "Windows.UI.Core.CoreWindow"
# explorer.exe 的桌面與工作列：不是檔案總管視窗。對它們送 WM_CLOSE 會跳出關機對話框，一律當成沒有前景
_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
BROWSERS = ("Google Chrome", "Microsoft Edge")  # 支援分頁操作、點歌、讀網址的瀏覽器
# UI Automation 的編號（UIAutomationClient.h）
_UIA_CLASS_NAME, _UIA_HAS_KEYBOARD_FOCUS, _UIA_VALUE, _TREE_DESCENDANTS = 30012, 30008, 30045, 4
_ADDRESS_BAR = "OmniboxViewViews"  # Chrome、Edge 網址列的類別名稱，和介面語言無關
_EXE_TO_APP = {exe.lower(): name for name, w in WINDOWS_APPS.items() if w for exe in w.get("exe", [])}
_ask_yield: Optional[Callable[[], None]] = None  # 請桌面角色讓出焦點（use_yield 注入；沒有開桌面角色時是 None）
_start_exes: Dict[str, str] = {}  # 執行檔（normcase）→ 開始功能表的標準名稱；apps 掃描成功後登記
_WNDENUMPROC = ctypes.CFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int  # 真正的 App 程序（商店 App 不是外框程序）
    exe: str  # 執行檔完整路徑；讀不到是空字串
    cls: str
    title: str


@functools.lru_cache(maxsize=None)
def _user32():
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.GetForegroundWindow.restype = wintypes.HWND
    lib.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    lib.GetClassNameW.argtypes = lib.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    lib.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    lib.EnumChildWindows.argtypes = [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]
    lib.IsWindowVisible.argtypes = lib.IsWindow.argtypes = lib.IsIconic.argtypes = lib.IsWindowEnabled.argtypes = [wintypes.HWND]
    lib.GetWindow.argtypes, lib.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    lib.GetWindowLongW.argtypes = lib.ShowWindow.argtypes = lib.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    lib.SetForegroundWindow.argtypes = [wintypes.HWND]
    lib.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return lib


@functools.lru_cache(maxsize=None)
def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.OpenProcess.argtypes, lib.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    lib.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    return lib


@functools.lru_cache(maxsize=None)
def _dwmapi():
    lib = ctypes.WinDLL("dwmapi")
    lib.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    return lib


@contextlib.contextmanager
def com(sta: bool = False) -> Iterator[None]:
    """目前的執行緒初始化 COM，離開時釋放。預設 MTA（UIA、音量要求）；殼層物件用 STA。介面物件不可帶出這個區塊或跨執行緒"""
    if not hasattr(sys, "coinit_flags"):
        sys.coinit_flags = 0  # comtypes 第一次 import 時會用這個值初始化當時的執行緒；預設是 STA
    import comtypes
    try:
        comtypes.CoInitializeEx(2 if sta else 0)
        done = True
    except OSError:  # 這個執行緒已經用另一種模式初始化過：沿用，不重複釋放
        done = False
    try:
        yield
    finally:
        if done:
            comtypes.CoUninitialize()


# ---------- 視窗資料 ----------
def exe_path(pid: int) -> str:
    """行程的執行檔完整路徑；行程已結束或權限不足回空字串"""
    k = _kernel32()
    handle = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(handle)


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _text(fn, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    fn(hwnd, buf, 512)
    return buf.value


def _core_pid(hwnd: int, host_pid: int) -> int:
    """商店 App 外框裡真正的程序；找不到回外框程序"""
    found: List[int] = []

    def visit(child, _):
        if _text(_user32().GetClassNameW, child) == _CORE_WINDOW and _pid_of(child) != host_pid:
            found.append(_pid_of(child))
            return False
        return True
    _user32().EnumChildWindows(hwnd, _WNDENUMPROC(visit), 0)
    return found[0] if found else host_pid


def window(hwnd: int) -> Optional[Window]:
    """視窗編號 → 視窗資料；視窗不存在回 None"""
    pid = _pid_of(hwnd) if hwnd else 0
    if not pid:
        return None
    exe = exe_path(pid)
    if ntpath.basename(exe).lower() == _STORE_HOST:
        pid = _core_pid(hwnd, pid)
        exe = exe_path(pid)
    return Window(hwnd, pid, exe, _text(_user32().GetClassNameW, hwnd), _text(_user32().GetWindowTextW, hwnd))


def foreground() -> Optional[Window]:
    """最前面的視窗；沒有、是桌面或工作列回 None"""
    w = window(_user32().GetForegroundWindow() or 0)
    return None if w is None or w.cls in _SHELL_CLASSES else w


def _is_app_window(hwnd: int) -> bool:
    """使用者看得到、會出現在工作列的視窗（排除工具視窗、附屬對話框、隱藏的商店 App 外框）"""
    u = _user32()
    if not u.IsWindowVisible(hwnd) or u.GetWindow(hwnd, _GW_OWNER) or u.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
        return False
    cloaked = wintypes.DWORD()
    _dwmapi().DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
    return not cloaked.value


def windows() -> List[Window]:
    """所有 App 視窗，由前到後（EnumWindows 的順序就是 Z 順序）；不含桌面與工作列"""
    handles: List[int] = []

    def visit(hwnd, _):
        if _is_app_window(hwnd):
            handles.append(hwnd)
        return True
    _user32().EnumWindows(_WNDENUMPROC(visit), 0)
    found = [window(h) for h in handles]
    return [w for w in found if w is not None and w.cls not in _SHELL_CLASSES]


# ---------- 視窗動作 ----------
def wait_until(done: Callable[[], bool], seconds: float) -> bool:
    """等到 done() 成立，最多 seconds 秒；回有沒有等到"""
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        # 有上限的輪詢，上限由呼叫端給（最長是關閉 App 的 3 秒）
        # ast-grep-ignore: no-sleep-in-router
        time.sleep(0.02)
    return True


def is_open(hwnd: int) -> bool:
    """視窗還在而且看得到（縮到系統匣的 App 會把視窗藏起來）"""
    return bool(_user32().IsWindow(hwnd) and _user32().IsWindowVisible(hwnd))


def activate(hwnd: int) -> bool:
    """切到最前面（縮到最小的先還原）。系統可能拒絕背景程式搶前景：回報實際結果"""
    u = _user32()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, _SW_RESTORE)
    u.SetForegroundWindow(hwnd)
    return wait_until(lambda: u.GetForegroundWindow() == hwnd, _ACTIVATE_WAIT_S)


def minimize(hwnd: int) -> bool:
    """縮到最小。用非同步版：對方視窗沒有回應時不會卡住指令執行緒"""
    _user32().ShowWindowAsync(hwnd, _SW_MINIMIZE)
    return wait_until(lambda: bool(_user32().IsIconic(hwnd)), _ACTIVATE_WAIT_S)


def request_close(hwnd: int) -> str:
    """送 WM_CLOSE（等於按視窗的 ✕），不強制結束。回失敗原因，成功是空字串"""
    if _user32().PostMessageW(hwnd, _WM_CLOSE, 0, 0):
        return ""
    code = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
    return "這個視窗以系統管理員執行，助手沒有權限關閉" if code == _ERROR_ACCESS_DENIED else f"系統錯誤 {code}"


# ---------- App 身分 ----------
def learn_names(names: Dict[str, str]) -> None:
    """登記開始功能表的名稱（執行檔 → 標準名稱），整份換掉"""
    global _start_exes
    _start_exes = {ntpath.normcase(exe): name for exe, name in names.items()}


def app_name(exe: str) -> str:
    """執行檔 → 標準名稱：詞庫的 windows.exe → 開始功能表的名稱（掃過才有）→ 執行檔名"""
    base = ntpath.basename(exe)  # 執行檔一律是 Windows 路徑，離線測試也在 macOS 上跑，不用 os.path
    return _EXE_TO_APP.get(base.lower()) or _start_exes.get(ntpath.normcase(exe)) or ntpath.splitext(base)[0]


def _is_own(exe: str, folder: Path = ROOT) -> bool:
    """本專案目錄底下的程式（桌面角色的 Electron、從 .venv 直接開的主控台）"""
    try:
        root, path = (ntpath.normcase(ntpath.abspath(p)) for p in (folder, exe))
        return ntpath.commonpath([path, root]) == root
    except ValueError:  # 不同磁碟
        return False


def _is_role(w: Window) -> bool:
    """桌面角色或聊天室的視窗"""
    return bool(w.exe) and _is_own(w.exe, ROOT / "desktop")


def _behind_role() -> Optional[Window]:
    """桌面角色或聊天室後面、使用者原本在用的視窗：由前到後第一個沒縮小的 App 視窗。它是置頂視窗（子母畫面、工作管理員）
    或被自己的對話框擋著時，看不出使用者在用哪一個，回 None"""
    u = _user32()
    for w in windows():
        if _is_role(w) or u.IsIconic(w.hwnd):
            continue
        unsure = u.GetWindowLongW(w.hwnd, _GWL_EXSTYLE) & _WS_EX_TOPMOST or not u.IsWindowEnabled(w.hwnd)
        return None if unsure else w
    return None


def target() -> Optional[Window]:
    """指令的對象：最前面的視窗；使用者正在桌面角色或聊天室打字時，是它後面的那一個（ADR 0050）"""
    w = foreground()
    return _behind_role() if w is not None and _is_role(w) else w


def is_front(hwnd: int) -> bool:
    """按鍵會不會送到這個視窗：它要真的在最前面。target() 可能是聊天室後面的視窗，這時按鍵會打進聊天室"""
    return _user32().GetForegroundWindow() == hwnd


def use_yield(ask: Callable[[], None]) -> None:
    """登記「請桌面角色讓出焦點」的做法。這裡是背景程式，Windows 不讓它切換前景，只能由擁有焦點的視窗自己交出去"""
    global _ask_yield
    _ask_yield = ask


def reach(hwnd: int) -> bool:
    """送按鍵前讓這個視窗真的到最前面：焦點在桌面角色或聊天室時請它讓出來，等不到回 False。
    別的 App 在最前面時不處理，不替使用者切換視窗"""
    w = foreground()
    if w is not None and not _is_role(w):
        return w.hwnd == hwnd
    if _ask_yield is not None:
        _ask_yield()
    return wait_until(lambda: is_front(hwnd), _YIELD_WAIT_S)


def read_front() -> Optional[FrontContext]:
    """讀最前面的 App（實測 p50 0.04 ms）；最前面是桌面角色或聊天室時讀它後面的 App。讀不到、桌面、工作列、助手的主控台都回 None"""
    try:
        w = target()
    except OSError:
        return None
    if w is None or not w.exe or _is_own(w.exe):
        return None
    name = app_name(w.exe)
    return FrontContext(name, APP_KIND.get(name, "other"), w.pid, w.hwnd)


def _address(hwnd: int) -> str:
    """用 UI Automation 讀網址列的文字；找不到、或使用者正在裡面打字（還不是目前的網址）回空字串"""
    from comtypes.client import CreateObject, GetModule
    lib = GetModule("UIAutomationCore.dll")
    root = CreateObject(lib.CUIAutomation8, interface=lib.IUIAutomation2)
    root.ConnectionTimeout = root.TransactionTimeout = int(CONTEXT_TIMEOUT_S * 1000)  # 預設的操作逾時是 20 秒
    bar = root.ElementFromHandle(hwnd).FindFirst(_TREE_DESCENDANTS, root.CreatePropertyCondition(_UIA_CLASS_NAME, _ADDRESS_BAR))
    if not bar or bar.GetCurrentPropertyValue(_UIA_HAS_KEYBOARD_FOCUS):
        return ""
    return bar.GetCurrentPropertyValue(_UIA_VALUE) or ""


def read_host(app: str) -> str:
    """前景瀏覽器目前分頁的 host。網址列平常不顯示 https://，要補上"""
    if app not in BROWSERS:
        return ""
    try:
        w = target()
        if w is None or app_name(w.exe) != app:
            return ""
        with com():
            text = _address(w.hwnd).strip()
    except (OSError, ImportError, COMError):
        return ""
    if not text or any(c.isspace() for c in text):
        return ""
    return parse_host(text if "://" in text.split("?")[0] else f"https://{text}")
