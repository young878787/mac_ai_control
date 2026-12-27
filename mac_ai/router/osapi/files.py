"""檔案：系統資料夾、搜尋、在 Finder／檔案總管中顯示、開檔。"""
from typing import List, Optional, Tuple

from mac_ai import config
from mac_ai.router.text.context import FileWords, FoundFiles


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import files
    else:
        from mac_ai.router.macos import files
    return files


def folder_path(key: str, default: str) -> Tuple[str, str]:
    """系統資料夾（詞庫 known_folders 的 key）→ (路徑, 原因)；不能用時路徑是空字串。default 是詞庫寫的路徑"""
    return _impl().folder_path(key, default)


def open_folder(path: str) -> Tuple[bool, str]:
    """用 Finder／檔案總管打開資料夾。回 (成功?, 失敗原因)"""
    return _impl().open_folder(path)


def find(scope: str, name: str, kinds: List[str], since: Optional[str]) -> FoundFiles:
    """在 scope 底下找檔名含每個詞、類型是 kinds 之一（詞庫 file_kinds 的 key，空的＝不限）、時間符合 since 的項目。只回家目錄裡的，不排序"""
    return _impl().find(scope, name, kinds, since)


def can_open(path: str) -> bool:
    """可以直接開（開了不等於執行程式）；不行的一律只顯示"""
    return _impl().can_open(path)


def open_file(path: str) -> Tuple[bool, str]:
    """用預設 App 開檔案或資料夾；呼叫前先問 can_open。回 (成功?, 失敗原因)"""
    return _impl().open_file(path)


def reveal(path: str) -> Tuple[bool, str]:
    """在 Finder／檔案總管中顯示並選取。回 (成功?, 失敗原因)"""
    return _impl().reveal(path)


def wording() -> FileWords:
    return _impl().wording()
