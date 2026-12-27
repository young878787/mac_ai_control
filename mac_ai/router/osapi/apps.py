"""App：已安裝清單。"""
from typing import Dict, Optional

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
