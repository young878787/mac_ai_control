"""App 清單與開關（osapi.apps 的 Windows 實作）：開始功能表（shell:AppsFolder）的名稱、AUMID、執行檔。
AUMID 與執行檔只留在這一層，路由只看標準名稱。"""
import ctypes
import functools
import re
import urllib.parse
from ctypes import wintypes
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from mac_ai.router.text.lexicon import WINDOWS_APPS, _compact
from mac_ai.router.windows import front

# 開始功能表裡不是 App 的項目：解除安裝、說明文件、網頁捷徑
_JUNK_NAME_RE = re.compile(r"解除安裝|移除|說明|手冊|讀我|網站|文件$|uninstall|\bhelp\b|\bmanuals?\b|\breadme\b|release notes|documentation|\bwebsite\b|\bdocs\b", re.I)
_JUNK_TARGET_RE = re.compile(r"\.(?:html?|url|txt|pdf|chm|rtf|md|ini|cfg)$|^https?:", re.I)

_SW_SHOWNORMAL = 1
_NOT_INSTALLED = "這台電腦沒有安裝"
_LAUNCH_ERRORS = {2: "找不到檔案", 3: "找不到路徑", 5: "沒有權限，或你取消了授權"}  # ShellExecuteW 的回傳值
_CLOSE_WAIT_S = 3.0  # 送出關閉後最多等這麼久看視窗有沒有關掉
_EXIT_WAIT_S = 1.0  # 視窗都關了之後，再等程式結束多久；還在就是縮到系統匣


@dataclass(frozen=True)
class StartItem:
    name: str  # 開始功能表顯示的名稱
    aumid: str
    target: str  # 捷徑指向的執行檔；商店 App 是空字串


_items: Dict[str, StartItem] = {}  # 標準名稱 → 開始功能表項目（最近一次成功的掃描）


def _read_start_menu() -> List[StartItem]:
    with front.com(sta=True):
        from comtypes.client import CreateObject
        folder = CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder")
        found = [StartItem(i.Name or "", i.Path or "", i.ExtendedProperty("System.Link.TargetParsingPath") or "") for i in folder.Items()]
        del folder
        return found


def _canonical() -> Dict[str, str]:
    """開始功能表名稱（compact）→ 詞庫的標準名稱"""
    return {_compact(s): name for name, w in WINDOWS_APPS.items() if w is not None for s in w.get("start", [name])}


def index_items(items: List[StartItem]) -> Dict[str, StartItem]:
    """去掉雜項、把詞庫有的換成標準名稱 → {標準名稱: 項目}；同名取第一個"""
    known, out = _canonical(), {}
    for item in items:
        if not item.name or not item.aumid or _JUNK_NAME_RE.search(item.name) or _JUNK_TARGET_RE.search(item.target or item.aumid):
            continue
        out.setdefault(known.get(_compact(item.name), item.name), item)
    return out


def scan_installed() -> Optional[Dict[str, str]]:
    """列出開始功能表的 App → {compact 名稱: 標準名稱}（實測 432 筆、約 0.7 秒）。查詢失敗回 None，保留上次的結果"""
    global _items
    try:
        items = index_items(_read_start_menu())
    except (OSError, ImportError, front.COMError):
        return None
    if not items:
        return None
    _items = items
    front.learn_names({item.target: name for name, item in items.items() if item.target})
    index: Dict[str, str] = {}
    for name, item in items.items():
        for label in (name, item.name):
            index.setdefault(_compact(label), name)
    return index


# ---------- 開關 App ----------
@functools.lru_cache(maxsize=None)
def _shell32():
    lib = ctypes.WinDLL("shell32", use_last_error=True)
    lib.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    lib.ShellExecuteW.restype = ctypes.c_void_p
    return lib


def launch(target: str, args: Optional[str] = None) -> Tuple[bool, str]:
    """ShellExecuteW 開一個程式、資料夾或 shell: 位置。target 由呼叫端查過白名單"""
    try:
        with front.com(sta=True):
            code = _shell32().ShellExecuteW(None, "open", target, args, None, _SW_SHOWNORMAL) or 0
    except (OSError, ImportError) as e:
        return False, str(e)[:120]
    return (True, "") if code > 32 else (False, _LAUNCH_ERRORS.get(code, f"系統錯誤 {code}"))


def _item(name: str) -> Optional[StartItem]:
    """標準名稱 → 開始功能表項目；還沒掃過（--text 一次性模式）就先掃一次"""
    if not _items:
        scan_installed()
    return _items.get(name)


def _windows_of(name: str) -> List[front.Window]:
    return [w for w in front.windows() if w.exe and front.app_name(w.exe) == name]


def open_app(name: str) -> Tuple[bool, str]:
    """已經開著：把最上面的那個視窗切到前景。沒開：用 AUMID 啟動（桌面程式與商店 App 都適用）"""
    if WINDOWS_APPS.get(name, {}) is None:
        return False, _NOT_INSTALLED
    item = _item(name)  # 先掃過，不在詞庫的 App 才對得到執行檔
    try:
        opened = _windows_of(name)
        if opened:
            return (True, "") if front.activate(opened[0].hwnd) else (False, "已經開著，但 Windows 不讓我切到最前面")
    except OSError as e:
        return False, str(e)[:120]
    return launch(f"shell:AppsFolder\\{item.aumid}") if item is not None else (False, _NOT_INSTALLED)


def quit_app(name: str) -> Tuple[bool, str]:
    """請每個視窗自己關閉，不結束程序：有未存檔內容時 App 會問使用者。檔案總管的程序同時是桌面，不檢查有沒有結束"""
    _item(name)
    try:
        opened = _windows_of(name)
        if not opened:
            return False, "沒有開著的視窗"
        refused = [reason for reason in (front.request_close(w.hwnd) for w in opened) if reason]
        if refused:
            return False, refused[0]
        if not front.wait_until(lambda: not any(front.is_open(w.hwnd) for w in opened), _CLOSE_WAIT_S):
            left = sum(front.is_open(w.hwnd) for w in opened)
            return False, f"還有 {left} 個視窗開著，可能在等你決定要不要存檔"
        if name != "Finder" and not front.wait_until(lambda: not any(front.exe_path(w.pid) for w in opened), _EXIT_WAIT_S):
            return True, "視窗都關了，程式還在背景執行"
    except OSError as e:
        return False, str(e)[:120]
    return True, ""


def open_url(url: str, browser: Optional[str] = None) -> Tuple[bool, str]:
    """只收 http(s)。網址來自搜尋結果或模型，會變成瀏覽器的命令列參數：引號、空白、反斜線先編碼，不能多帶出別的參數"""
    if not url.startswith(("http://", "https://")):
        return False, "不是網頁網址"
    url = re.sub(r'[\s"\\\x00-\x1f]', lambda m: urllib.parse.quote(m[0]), url)
    if browser is None:
        return launch(url)
    item = _item(browser)
    try:
        exe = item.target if item is not None and item.target else next((w.exe for w in _windows_of(browser)), "")
    except OSError as e:
        return False, str(e)[:120]
    return launch(exe, f'"{url}"') if exe else (False, _NOT_INSTALLED)


def open_with(app: str, path: str) -> Tuple[bool, str]:
    item = _item(app)
    if item is None or not item.target:
        return False, _NOT_INSTALLED
    return launch(item.target, f'"{path}"')
