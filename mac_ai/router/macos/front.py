"""讀最前面的 App 與瀏覽器目前分頁的網站（osapi.front 的 macOS 實作）。只在執行階段呼叫。"""
import os
import re
from typing import Callable, List, Optional, Tuple

from mac_ai.config import CONTEXT_TIMEOUT_S, ROOT
from mac_ai.router.macos.base.proc import _run
from mac_ai.router.text.context import FrontContext, parse_host
from mac_ai.router.text.lexicon import APP_KIND

Runner = Callable[[List[str], Optional[float]], Tuple[bool, str]]

_BUNDLE_PATH_RE = re.compile(r'bundle path="(?P<path>[^"]+\.app)"')
_PID_RE = re.compile(r"\bpid\s*=\s*(\d+)")
TAB_BROWSERS = ("Safari", "Google Chrome")  # 支援分頁操作、點歌、讀網址的瀏覽器；沒有明確目標時依此順序挑
# 讀網址：實測 Safari 約 200 ms
_URL_SCRIPTS = {
    "Safari": 'tell application "Safari" to return URL of current tab of front window',
    "Google Chrome": 'tell application "Google Chrome" to return URL of active tab of front window',
}


def parse_front(info: str) -> Optional[FrontContext]:
    """lsappinfo info 的輸出 → FrontContext。名稱取 bundle 路徑的檔名：lsappinfo 的 name 是程序名
    （實測 VS Code 回報 "Code"），對不上詞庫。本專案目錄底下的 App（桌面角色的 Electron）視為沒有上下文"""
    m = _BUNDLE_PATH_RE.search(info)
    if not m:
        return None
    path = m["path"]
    if os.path.commonpath([os.path.abspath(path), str(ROOT)]) == str(ROOT):
        return None
    app = os.path.basename(path)[:-4]
    pid = _PID_RE.search(info)
    return FrontContext(app, APP_KIND.get(app, "other"), int(pid[1]) if pid else 0)


def use_yield(ask: Callable[[], None]) -> None:
    """macOS 的桌面角色是 panel，打字時前景 App 不變，不需要讓出焦點"""


def read_front(run: Optional[Runner] = None) -> Optional[FrontContext]:
    """讀最前面的 App。用 lsappinfo（實測兩次呼叫合計約 15 ms；osascript 問 System Events 要 220 ms 以上）。
    讀不到、逾時一律回傳 None（呼叫端退回預設行為，不猜）"""
    run = run or _run
    ok, asn = run(["lsappinfo", "front"], CONTEXT_TIMEOUT_S)
    if not ok or not asn.strip():
        return None
    ok, info = run(["lsappinfo", "info", "-only", "bundlepath", "-only", "pid", asn.strip()], CONTEXT_TIMEOUT_S)
    return parse_front(info) if ok else None


def read_host(app: str, run: Optional[Runner] = None) -> str:
    """前景瀏覽器目前分頁的 host；不支援的瀏覽器、沒有視窗、逾時（含等待自動化授權）都回傳空字串"""
    script = _URL_SCRIPTS.get(app)
    if script is None:
        return ""
    ok, out = (run or _run)(["osascript", "-e", script], CONTEXT_TIMEOUT_S)
    return parse_host(out) if ok else ""
