"""App：已安裝清單、開、關、用指定的 App 開資料夾、用瀏覽器開網址。
動作一律回 (成功?, 說明)：失敗時說明是原因，成功時是要一起告訴使用者的補充（多半是空字串）。"""
from typing import Dict, Optional, Tuple

from mac_ai import config


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import apps
    else:
        from mac_ai.router.macos import apps
    return apps


def scan_installed() -> Optional[Dict[str, str]]:
    """已安裝 App → {compact 名稱: 標準名稱}；查詢失敗回 None（呼叫端沿用舊清單）"""
    return _impl().scan_installed()


def open_app(name: str) -> Tuple[bool, str]:
    """開 App（標準名稱）；已經開著就切到最前面"""
    return _impl().open_app(name)


def quit_app(name: str) -> Tuple[bool, str]:
    """請 App 自己關閉，不強制結束；有未存檔內容時由 App 詢問使用者"""
    return _impl().quit_app(name)


def open_url(url: str, browser: Optional[str] = None) -> Tuple[bool, str]:
    """用瀏覽器開網址（開新分頁）；沒指定就用預設瀏覽器"""
    return _impl().open_url(url, browser)


def open_with(app: str, path: str) -> Tuple[bool, str]:
    """用指定的 App 開一個資料夾（專案）。path 由呼叫端查過白名單"""
    return _impl().open_with(app, path)
