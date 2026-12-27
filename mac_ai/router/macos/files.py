"""檔案（osapi.files 的 macOS 實作）：系統資料夾、Spotlight 搜尋（mdfind）、在 Finder 中顯示、開檔。"""
import os
import re
from typing import List, Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S, FILE_SEARCH_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run
from mac_ai.router.text.context import FileWords, FoundFiles
from mac_ai.router.text.lexicon import LEXICON

_KINDS = LEXICON["file_kinds"]
_SINCE_PREDICATE = {
    "today": "kMDItemFSContentChangeDate >= $time.today",
    "yesterday": "kMDItemFSContentChangeDate >= $time.today(-1) && kMDItemFSContentChangeDate < $time.today",
    "this_week": "kMDItemFSContentChangeDate >= $time.this_week",
    "recent": "kMDItemFSContentChangeDate >= $time.today(-7)",
}
# 開檔等於執行：這些類型（以及沒有副檔名但有執行權限的檔案）一律只在 Finder 中顯示
DANGEROUS_EXT = {
    ".app", ".command", ".tool", ".sh", ".terminal", ".pkg", ".mpkg", ".workflow", ".scpt", ".scptd",
    ".applescript", ".jar", ".webloc", ".inetloc", ".fileloc",
}
_EXCLUDE_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "site-packages"}
_BUNDLE_SUFFIXES = (".app", ".framework", ".bundle")
_MAX_SCAN = 20000  # 一次最多處理這麼多筆 mdfind 輸出（只比對類型的搜尋可能有幾十萬筆）

def folder_path(key: str, default: str) -> Tuple[str, str]:
    path = os.path.normpath(os.path.expanduser(default))
    return (path, "") if os.path.isdir(path) else ("", f"資料夾不存在：{path}")


def open_folder(path: str) -> Tuple[bool, str]:
    ok, err = _run(["open", path], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


# ---------- 檔案搜尋 ----------
def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_predicate(name: str = "", kinds: Optional[List[str]] = None, since: Optional[str] = None) -> str:
    """Spotlight 查詢字串。檔名每個詞各自比對（大小寫不分、包含即可）；使用者字串裡的 * ? 先拿掉，" \\ 跳脫"""
    parts = [f'kMDItemFSName == "*{_esc(t)}*"cd' for t in re.sub(r"[*?]", "", name).split()]
    utis = [u for k in (kinds or []) for u in _KINDS[k]["uti"]]
    if utis:
        parts.append("(" + " || ".join(f'kMDItemContentTypeTree == "{u}"' for u in utis) + ")")
    if since:
        parts.append(_SINCE_PREDICATE[since])
    return " && ".join(parts) or 'kMDItemFSName == "*"'


def _filter_results(lines: List[str], home: str) -> List[str]:
    """只留家目錄底下、不在 ~/Library、隱藏資料夾、node_modules 之類、套件（.app 等）內部的結果"""
    home_real = os.path.realpath(home)
    kept = []
    for line in lines[:_MAX_SCAN]:
        path = line.strip()
        if not path.startswith(home + os.sep):
            continue
        parts = path[len(home) + 1:].split(os.sep)
        if parts[0] == "Library" or any(p.startswith(".") or p in _EXCLUDE_DIRS for p in parts):
            continue
        if any(p.endswith(_BUNDLE_SUFFIXES) for p in parts[:-1]):
            continue
        real = os.path.realpath(path)
        if real != home_real and not real.startswith(home_real + os.sep):
            continue
        kept.append(path)
    return kept


def find(scope: str, name: str, kinds: List[str], since: Optional[str]) -> FoundFiles:
    ok, out = _run(["mdfind", "-onlyin", scope, build_predicate(name, kinds, since)], FILE_SEARCH_TIMEOUT_S)
    return FoundFiles(_filter_results(out.splitlines(), os.path.expanduser("~"))) if ok else FoundFiles([], out)


# ---------- 顯示與開檔 ----------
def is_dangerous(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    if ext in DANGEROUS_EXT:
        return True
    return not ext and os.path.isfile(path) and os.access(path, os.X_OK)


def can_open(path: str) -> bool:
    return not is_dangerous(path)


def open_file(path: str) -> Tuple[bool, str]:
    return _run(["open", path], EXTERNAL_TIMEOUT_S)


def reveal(path: str) -> Tuple[bool, str]:
    return _run(["open", "-R", path], EXTERNAL_TIMEOUT_S)


def wording() -> FileWords:
    return FileWords(reveal="在 Finder 中顯示", refused="這是可執行檔，只在 Finder 中顯示", scope="家目錄，不含 ~/Library")
