"""檔案：系統資料夾。"""
from typing import Tuple

from mac_ai import config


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
