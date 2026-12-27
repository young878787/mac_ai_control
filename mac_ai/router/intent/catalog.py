"""本機目錄：詞庫 App ＋ 已安裝 App 清單 ＋ 專案。範圍判斷（domain.py）只透過這裡唯讀查詢。
這裡不碰作業系統：掃描函式由組裝處（pipeline）用 use_scanner 注入（osapi.apps.scan_installed）。"""
import threading
import time
from typing import Callable, Dict, Optional, Tuple

from mac_ai.config import APP_INDEX_REFRESH_S
from mac_ai.router.text.lexicon import _compact, resolve_app, resolve_project

Scan = Callable[[], Optional[Dict[str, str]]]


def _no_scanner() -> Optional[Dict[str, str]]:
    return None


_scan_installed: Scan = _no_scanner


def use_scanner(scan: Scan) -> None:
    """設定掃描函式：回傳 {compact 名稱: 標準名稱}，失敗回 None"""
    global _scan_installed
    _scan_installed = scan


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="catalog-refresh", daemon=True).start()


class Catalog:
    """已安裝 App 清單。main.py 啟動時先掃一次；沒先掃的（--text）第一次用到才掃。
    過期由 refresh_if_stale()（每次指令開始時）在背景更新：更新期間與更新失敗都沿用上次成功的清單，單句路由不等掃描"""

    def __init__(self, scan: Optional[Scan] = None, clock: Callable[[], float] = time.monotonic,
                 refresh_s: float = APP_INDEX_REFRESH_S, start: Callable[[Callable[[], None]], None] = _in_background):
        self._scan = scan
        self._clock = clock
        self._refresh_s = refresh_s
        self._start = start
        self._installed: Optional[Dict[str, str]] = None
        self._scanned_at = 0.0
        self._updating = threading.Lock()  # 拿著＝正在背景更新，不重複起執行緒
        self.scans = 0

    def refresh(self) -> None:
        try:
            found = (self._scan or _scan_installed)()
        except OSError:
            found = None
        if found is not None or self._installed is None:
            self._installed = found or {}
        self._scanned_at = self._clock()
        self.scans += 1

    def _refresh_in_background(self) -> None:
        try:
            self.refresh()
        finally:
            self._updating.release()

    def refresh_if_stale(self) -> None:
        if self._installed is None or self._clock() - self._scanned_at < self._refresh_s:
            return
        if self._updating.acquire(blocking=False):
            self._start(self._refresh_in_background)

    def installed(self) -> Dict[str, str]:
        if self._installed is None:
            self.refresh()
        return self._installed or {}

    def resolve_app(self, token: str, candidates: bool = False) -> Optional[Tuple[str, str, str]]:
        """詞庫（別名、容錯）優先，再查已安裝 App（完全比對）。回傳 (標準名稱, 信心, 說明)"""
        hit = resolve_app(token, candidates)
        if hit is not None and hit[1] == "exact":
            return hit
        name = self.installed().get(_compact(token))
        if name is not None:
            return name, "exact", ""
        return hit

    def resolve_project(self, token: str, candidates: bool = False):
        return resolve_project(token, candidates)


DEFAULT = Catalog()
