"""截圖（osapi.capture 的 macOS 實作）：screencapture 截圖、sips 縮圖與轉檔、JXA 查視窗"""
import json
from pathlib import Path
from typing import Callable, Optional, Tuple

from mac_ai.config import EXTERNAL_TIMEOUT_S, POLL_TIMEOUT_S
from mac_ai.router.macos.base.proc import _run
from mac_ai.router.macos.front import TAB_BROWSERS
from mac_ai.router.text.context import ShotWindow

# CGWindowList 由前到後排序：第一個符合的就是最前面的瀏覽器視窗（layer 0＝一般視窗，排除選單列、浮動面板）
_FRONT_BROWSER_WINDOW_SCRIPT = (
    'ObjC.import("CoreGraphics");'
    "const owners = __OWNERS__;"
    "const wins = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly, 0)));"
    "const w = wins.find(w => w.kCGWindowLayer === 0 && owners.includes(w.kCGWindowOwnerName)"
    " && w.kCGWindowBounds.Width > 300 && w.kCGWindowBounds.Height > 200);"
    'w ? [w.kCGWindowNumber, w.kCGWindowOwnerName, (w.kCGWindowName || "").replace(/\\s+/g, " ")].join("\\t") : ""'
)


def _chrome_loading() -> bool:
    ok, out = _run(["osascript", "-e", 'tell application "Google Chrome" to return loading of active tab of front window'], POLL_TIMEOUT_S)
    return ok and out.lower() == "true"


def loading_probe(browser: Optional[str]) -> Optional[Callable[[], bool]]:
    return _chrome_loading if browser == "Google Chrome" else None


def _front_browser_window(browser: Optional[str]) -> Optional[ShotWindow]:
    """最前面的瀏覽器視窗；沒有瀏覽器視窗（沒開、最小化、在別的桌面）或查詢失敗回傳 None"""
    owners = [browser] if browser in TAB_BROWSERS else list(TAB_BROWSERS)
    script = _FRONT_BROWSER_WINDOW_SCRIPT.replace("__OWNERS__", json.dumps(owners))
    ok, out = _run(["osascript", "-l", "JavaScript", "-e", script], POLL_TIMEOUT_S)
    parts = out.split("\t") if ok else []
    if len(parts) < 2 or not parts[0].isdigit():
        return None
    return ShotWindow(int(parts[0]), parts[1], parts[2] if len(parts) > 2 else "")


def pick(scope: str, browser: Optional[str]) -> Tuple[Optional[ShotWindow], str]:
    """只有說到頁面才找瀏覽器視窗，找不到就截整個主螢幕"""
    return (_front_browser_window(browser) if scope == "page" else None), ""


def take(window: Optional[ShotWindow], path: Path) -> Tuple[bool, str, Optional[ShotWindow]]:
    def shoot(*args: str) -> Tuple[bool, str]:
        ok, err = _run(["screencapture", "-x", *args, str(path)], EXTERNAL_TIMEOUT_S)
        return ok and path.exists() and path.stat().st_size > 0, err
    if window is not None and shoot("-o", "-l", str(window.id))[0]:
        return True, "", window
    ok, err = shoot("-m")
    return ok, "" if ok else f"{err or '沒有輸出檔'}；請確認已授權螢幕錄製", None


def shrink(source: Path, target: Path, max_px: int) -> Tuple[bool, str]:
    ok, err = _run(["sips", "-Z", str(max_px), str(source), "--out", str(target)], EXTERNAL_TIMEOUT_S)
    return ok and target.exists(), err


def to_jpeg(source: Path, target: Path, quality: int) -> bool:
    """sips 不能寫 WebP（實測），所以送 JPEG"""
    ok, _ = _run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", str(quality), str(source), "--out", str(target)], EXTERNAL_TIMEOUT_S)
    return ok and target.exists()
