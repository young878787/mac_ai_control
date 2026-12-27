"""檔案（osapi.files 的 Windows 實作）：系統資料夾。"""
import ctypes
import functools
import os
import uuid
from ctypes import wintypes
from typing import Tuple

from mac_ai.router.windows import apps

# 使用者可以把「文件」「桌面」搬到 OneDrive 或別的磁碟，不能用 ~/Documents 猜，要問系統
_KNOWN_FOLDERS = {
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Home": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
}
_APPS_FOLDER = "shell:AppsFolder"  # Windows 沒有「應用程式」資料夾；這是列出所有 App 的虛擬資料夾


@functools.lru_cache(maxsize=None)
def _shell32():
    lib = ctypes.WinDLL("shell32", use_last_error=True)
    lib.SHGetKnownFolderPath.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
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


def open_folder(path: str) -> Tuple[bool, str]:
    return apps.launch(path)
