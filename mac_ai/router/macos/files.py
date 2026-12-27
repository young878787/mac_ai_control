"""檔案（osapi.files 的 macOS 實作）。"""
import os
from typing import Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run


def folder_path(key: str, default: str) -> Tuple[str, str]:
    path = os.path.normpath(os.path.expanduser(default))
    return (path, "") if os.path.isdir(path) else ("", f"資料夾不存在：{path}")


def open_folder(path: str) -> Tuple[bool, str]:
    ok, err = _run(["open", path], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err
