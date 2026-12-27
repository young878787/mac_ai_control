"""檔案（osapi.files 的 Windows 實作）：系統資料夾、Windows Search（唯讀）加直接掃描、在檔案總管中顯示、只開白名單類型。
搜尋、顯示、開檔都核對最終路徑在家目錄內：Junction、符號連結指到外面的不算。"""
import ctypes
import functools
import os
import re
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from mac_ai.config import FILE_SEARCH_TIMEOUT_S
from mac_ai.router.text.context import FileWords, FoundFiles
from mac_ai.router.text.lexicon import LEXICON
from mac_ai.router.windows import apps, front

# 使用者可以把「文件」「桌面」搬到 OneDrive 或別的磁碟，不能用 ~/Documents 猜，要問系統
_KNOWN_FOLDERS = {
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Home": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
}
_KINDS = LEXICON["file_kinds"]
_OPEN_EXT = {"." + ext for kind in _KINDS.values() for ext in kind["ext"]}  # 只開這些類型；其他（程式、指令檔、捷徑、網頁、壓縮檔、沒有副檔名）一律只顯示
_EXCLUDE_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "site-packages"}
_INDEX_WAIT_S = 2.0  # 索引最多用這麼久（實測 8～900 ms），剩下的時間留給直接掃描；合計不超過 FILE_SEARCH_TIMEOUT_S
_CHECK_S = 0.3  # 掃描提早這麼久結束，留給最後核對位置
_MAX_ROWS = 2000  # 索引一次最多取這麼多筆，修改時間新的優先
_APPS_FOLDER = "shell:AppsFolder"  # Windows 沒有「應用程式」資料夾；這是列出所有 App 的虛擬資料夾


@functools.lru_cache(maxsize=None)
def _shell32():
    lib = ctypes.WinDLL("shell32", use_last_error=True)
    lib.SHGetKnownFolderPath.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    lib.ILCreateFromPathW.argtypes, lib.ILCreateFromPathW.restype = [wintypes.LPCWSTR], ctypes.c_void_p
    lib.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
    lib.ILFree.argtypes, lib.ILFree.restype = [ctypes.c_void_p], None
    return lib


def _known_folder(key: str) -> str:
    """系統資料夾的實際路徑；查不到回空字串"""
    out = ctypes.c_void_p()
    failed = _shell32().SHGetKnownFolderPath(uuid.UUID(_KNOWN_FOLDERS[key]).bytes_le, 0, None, ctypes.byref(out))
    try:
        return "" if failed or not out.value else ctypes.wstring_at(out.value)
    finally:
        if out.value:
            ole32 = ctypes.WinDLL("ole32")
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole32.CoTaskMemFree(out)


def inside_home(path: str) -> bool:
    """最終路徑（解開捷徑、Junction、符號連結之後）在家目錄內"""
    home, real = (os.path.normcase(os.path.realpath(p)) for p in (os.path.expanduser("~"), path))
    return real == home or real.startswith(home.rstrip(os.sep) + os.sep)


def folder_path(key: str, default: str) -> Tuple[str, str]:
    if key == "Applications":
        return _APPS_FOLDER, ""
    if key not in _KNOWN_FOLDERS:
        return "", f"不認得的資料夾：{key}"
    try:
        path = _known_folder(key)
    except OSError as e:
        return "", str(e)[:120]
    if not path or not os.path.isdir(path):
        return "", f"資料夾不存在：{path or key}"
    if not inside_home(path):
        return "", f"這個資料夾被移到家目錄外（{path}），助手只處理家目錄裡的東西"
    return path, ""


def _as_folder(path: str) -> str:
    return path.rstrip(os.sep) + os.sep  # 結尾加分隔：旁邊有同名 .exe 時不會開到它


def open_folder(path: str) -> Tuple[bool, str]:
    return apps.launch(path if path == _APPS_FOLDER else _as_folder(path))


# ---------- 檔案搜尋 ----------
def _words(name: str) -> List[str]:
    return [t.lower() for t in re.sub(r"[*?]", "", name).split()]


def _since_range(since: str) -> Tuple[datetime, datetime]:
    """今天、昨天、這週（從星期日算）、最近（7 天）→ 本地時間的 [開始, 結束)"""
    now = datetime.now().astimezone()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = {"today": today, "yesterday": today - timedelta(days=1), "this_week": today - timedelta(days=(today.weekday() + 1) % 7),
             "recent": today - timedelta(days=7)}[since]
    return start, today if since == "yesterday" else now + timedelta(days=1)


def _sql_text(s: str) -> str:
    return s.replace("'", "''")


def _scope_sql(folder: str) -> str:
    return f"SCOPE='file:{_sql_text(folder.replace(os.sep, '/'))}'"


def _where(scope: str, name: str, kinds: List[str], since: Optional[str]) -> str:
    """Windows Search 的條件。使用者的字只會出現在字串裡：單引號加倍，% _ [ 用方括號跳脫"""
    parts = [_scope_sql(scope)]
    parts += [f"System.FileName LIKE '%{_sql_text(re.sub(r'[%_[]', lambda m: f'[{m[0]}]', t))}%'" for t in _words(name)]
    types = [f"System.FileExtension = '.{ext}'" for k in kinds for ext in _KINDS[k]["ext"]]
    if "folder" in kinds:
        types.append("System.ItemType = 'Directory'")
    if types:
        parts.append(f"({' OR '.join(types)})")
    if since:
        parts.append(f"System.DateModified >= '{_since_range(since)[0].astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}'")
    return " AND ".join(parts)


def _query(where: str, probes: List[str]) -> Tuple[List[str], List[str]]:
    from comtypes.client import CreateObject
    conn = CreateObject("ADODB.Connection", dynamic=True)
    conn.ConnectionTimeout = conn.CommandTimeout = int(_INDEX_WAIT_S)
    conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
    try:
        def rows(top: int, condition: str, order: str = "") -> List[str]:
            result = conn.Execute(f"SELECT TOP {top} System.ItemUrl FROM SystemIndex WHERE {condition}{order}")
            records = result[0] if isinstance(result, tuple) else result
            urls = [] if records.EOF else list(records.GetRows()[0])
            return [u[5:].replace("/", os.sep) for u in urls if u and u.startswith("file:")]
        return rows(_MAX_ROWS, where, " ORDER BY System.DateModified DESC"), [p for p in probes if not rows(1, _scope_sql(p))]
    finally:
        conn.Close()


def _index(where: str, probes: List[str]) -> Optional[Tuple[List[str], List[str]]]:
    """問 Windows Search → (符合的路徑, probes 裡不在索引內的資料夾)；沒開、失敗或太慢回 None。在另一個執行緒跑，卡住也不會拖住指令"""
    out: List[Tuple[List[str], List[str]]] = []

    def run() -> None:
        try:
            with front.com():
                out.append(_query(where, probes))
        except (OSError, ImportError, front.COMError):
            pass
    worker = threading.Thread(target=run, name="file-index", daemon=True)
    worker.start()
    worker.join(_INDEX_WAIT_S)
    return out[0] if out else None


def _skipped(name: str) -> bool:
    return name.startswith((".", "~$")) or name.lower() in _EXCLUDE_DIRS  # ~$ 是 Office 開著檔案時的暫存檔


def _scan(root: str, home: str, match: Callable[[str, bool], bool], deadline: float) -> Tuple[List[str], bool]:
    """直接走訪資料夾（由淺到深，不進入 Junction 與符號連結）→ (符合的路徑, 有沒有找完)"""
    found, queue = [], deque([root])
    while queue:
        if time.monotonic() > deadline:
            return found, False
        folder = queue.popleft()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            if _skipped(e.name) or (folder == home and e.name.lower() == "appdata"):
                continue
            is_dir = e.is_dir(follow_symlinks=False) and not e.is_junction()
            if match(e.path, is_dir):
                found.append(e.path)
            if is_dir:
                queue.append(e.path)
    return found, True


def _matcher(name: str, kinds: List[str], since: Optional[str]) -> Callable[[str, bool], bool]:
    words, exts = _words(name), {"." + ext for k in kinds for ext in _KINDS[k]["ext"]}
    start, end = (t.timestamp() for t in _since_range(since)) if since else (0.0, 0.0)

    def match(path: str, is_dir: bool) -> bool:
        base = os.path.basename(path).lower()
        if not all(w in base for w in words):
            return False
        if kinds and not (("folder" in kinds) if is_dir else os.path.splitext(base)[1] in exts):
            return False
        try:
            return not since or start <= os.stat(path).st_mtime < end
        except OSError:
            return False
    return match


def _keep(paths: List[str], home: str, deadline: float) -> Tuple[List[str], bool]:
    """去掉重複、已經不在、AppData、隱藏資料夾、node_modules 之類，以及實際位置在家目錄外的 → (留下的, 有沒有檢查完)"""
    prefix = os.path.normcase(home) + os.sep
    kept, seen = [], set()
    parents: Dict[str, bool] = {}
    for path in paths:
        key = os.path.normcase(path)
        if key in seen or not key.startswith(prefix):
            continue
        seen.add(key)
        parts = path[len(prefix):].split(os.sep)
        if parts[0].lower() == "appdata" or any(_skipped(p) for p in parts) or not os.path.lexists(path):
            continue
        if time.monotonic() > deadline:
            return kept, False
        parent = os.path.dirname(key)
        if parent not in parents:
            parents[parent] = inside_home(parent)
        if parents[parent] and (not (os.path.islink(path) or os.path.isjunction(path)) or inside_home(path)):
            kept.append(os.path.join(home, *parts))
    return kept, True


def _indexed_poorly(scope: str) -> List[str]:
    """scope 本身，加上底下常用但可能沒被索引的資料夾（「下載」預設就不在索引內）"""
    folders = [scope]
    for key in ("Downloads", "Desktop", "Documents"):
        try:
            path = _known_folder(key)
        except OSError:
            continue
        if path and os.path.normcase(path).startswith(os.path.normcase(scope) + os.sep) and os.path.isdir(path):
            folders.append(path)
    return folders


def find(scope: str, name: str, kinds: List[str], since: Optional[str]) -> FoundFiles:
    """先問索引；不在索引內的資料夾（或索引不能用時的整個範圍）直接掃描。兩段合計不超過 FILE_SEARCH_TIMEOUT_S"""
    deadline = time.monotonic() + FILE_SEARCH_TIMEOUT_S
    home, scope = os.path.normpath(os.path.expanduser("~")), os.path.normpath(scope)
    match = _matcher(name, kinds, since)
    hits, missing = _index(_where(scope, name, kinds, since), _indexed_poorly(scope)) or ([], [scope])
    paths, complete = [p for p in hits if match(p, os.path.isdir(p))], True
    for folder in [scope] if scope in missing else missing:
        more, done = _scan(folder, home, match, deadline - _CHECK_S)
        paths, complete = paths + more, complete and done
    kept, checked = _keep(paths, home, deadline)
    complete = complete and checked
    return FoundFiles(kept, "" if kept or complete else "時間到了還沒找完，說清楚在哪個資料夾會比較快", complete)


# ---------- 顯示與開檔 ----------
def _refusal(path: str) -> str:
    """動作前再核對一次（清單可能是一分鐘前的）；可以回空字串"""
    if not os.path.lexists(path):
        return "檔案已經不在了"
    return "" if inside_home(path) else "實際位置在家目錄外，助手只處理家目錄裡的東西"


def can_open(path: str) -> bool:
    """只開詞庫 file_kinds 的類型與一般資料夾；連結要連最終的檔案一起看"""
    real = os.path.realpath(path)
    if os.path.isdir(real):
        return ".{" not in os.path.basename(real)  # 名稱帶 CLSID 的資料夾會變成系統項目
    return all(os.path.splitext(p)[1].lower() in _OPEN_EXT for p in (path, real))


def open_file(path: str) -> Tuple[bool, str]:
    reason = _refusal(path) or ("" if can_open(path) else "這種檔案只顯示、不打開")
    if reason:
        return False, reason
    return apps.launch(_as_folder(path) if os.path.isdir(path) else path)


def reveal(path: str) -> Tuple[bool, str]:
    reason = _refusal(path)
    if reason:
        return False, reason
    try:
        with front.com(sta=True):
            shell = _shell32()
            item = shell.ILCreateFromPathW(path)
            if not item:
                return False, "檔案總管找不到這個位置"
            try:
                code = shell.SHOpenFolderAndSelectItems(item, 0, None, 0)
            finally:
                shell.ILFree(item)
    except (OSError, ImportError) as e:
        return False, str(e)[:120]
    return (True, "") if code == 0 else (False, f"系統錯誤 {code & 0xFFFFFFFF:#010x}")


def wording() -> FileWords:
    return FileWords(reveal="在檔案總管中顯示", refused="這種檔案可能會執行程式，只在檔案總管中顯示", scope="家目錄，不含 AppData")
