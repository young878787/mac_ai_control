"""App 清單（osapi.apps 的 macOS 實作）。"""
import os
from typing import Dict, Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run
from mac_ai.router.text.lexicon import _compact

APP_DIRS = ("/Applications", "/System/Applications", "~/Applications")
_DISPLAY_SEP = "   kMDItemDisplayName = "
_SCAN_TIMEOUT_S = 5.0


def scan_installed() -> Optional[Dict[str, str]]:
    """用 Spotlight 列出已安裝 App → {compact 名稱: 標準名稱（.app 檔名）}。
    bundle 檔名與系統語言的顯示名稱（『計算機』『郵件』）都查得到；包在其他 .app 裡面的不算。查詢失敗回 None"""
    cmd = ["mdfind"]
    for d in APP_DIRS:
        cmd += ["-onlyin", os.path.expanduser(d)]
    cmd += ['kMDItemContentType == "com.apple.application-bundle"', "-attr", "kMDItemDisplayName"]
    ok, out = _run(cmd, _SCAN_TIMEOUT_S)
    if not ok:
        return None
    index: Dict[str, str] = {}
    for line in out.splitlines():
        path, _, display = line.partition(_DISPLAY_SEP)
        path = path.strip()
        if not path.endswith(".app") or ".app/" in path:
            continue
        name = os.path.basename(path)[:-4]
        for label in (name, display.strip()):
            key = _compact(label)
            if key and key != "(null)":
                index.setdefault(key, name)
    return index


def open_app(name: str) -> Tuple[bool, str]:
    ok, err = _run(["open", "-a", name], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def quit_app(name: str) -> Tuple[bool, str]:
    ok, err = _run(["osascript", "-e", f'tell application "{name}" to quit'], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def open_url(url: str, browser: Optional[str] = None) -> Tuple[bool, str]:
    ok, err = _run(["open", "-a", browser, url] if browser else ["open", url], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err


def open_with(app: str, path: str) -> Tuple[bool, str]:
    ok, err = _run(["open", "-a", app, path], EXTERNAL_TIMEOUT_S)
    return ok, "" if ok else err
