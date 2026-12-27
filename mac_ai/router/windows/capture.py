"""截圖（osapi.capture 的 Windows 實作）：整個主螢幕用 Pillow，單一視窗用 PrintWindow（被擋住也畫得出來）。
Pillow 的單視窗截圖是從視窗的 DC 複製，Chrome、Edge 由顯示卡畫的內容會是黑的，所以不用。
指定的視窗截不到就回失敗，不改截整個桌面（ADR 0047）。中間檔用 BMP：4K 畫面存 PNG 太慢。"""
import ctypes
import functools
from ctypes import wintypes
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from mac_ai.router.text.context import ShotWindow
from mac_ai.router.windows import front

_PW_RENDERFULLCONTENT = 2  # 連顯示卡合成的內容一起畫（Windows 8.1 起）
_DPI_PER_MONITOR_V2 = -4
_MIN_W, _MIN_H = 300, 200  # 比這小的不是主要視窗（工具列、通知）


class _BitmapInfo(ctypes.Structure):  # BITMAPINFOHEADER
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG), ("planes", wintypes.WORD), ("bits", wintypes.WORD),
                ("compression", wintypes.DWORD), ("image_size", wintypes.DWORD), ("x_ppm", wintypes.LONG), ("y_ppm", wintypes.LONG),
                ("used", wintypes.DWORD), ("important", wintypes.DWORD)]


@functools.lru_cache(maxsize=None)
def _user32():
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.IsIconic.argtypes = lib.IsHungAppWindow.argtypes = [wintypes.HWND]
    lib.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    lib.GetDC.argtypes, lib.GetDC.restype = [wintypes.HWND], wintypes.HDC
    lib.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    lib.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    lib.SetThreadDpiAwarenessContext.argtypes, lib.SetThreadDpiAwarenessContext.restype = [ctypes.c_void_p], ctypes.c_void_p
    return lib


@functools.lru_cache(maxsize=None)
def _gdi32():
    lib = ctypes.WinDLL("gdi32")
    lib.CreateCompatibleDC.argtypes, lib.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
    lib.CreateCompatibleBitmap.argtypes, lib.CreateCompatibleBitmap.restype = [wintypes.HDC, ctypes.c_int, ctypes.c_int], wintypes.HBITMAP
    lib.SelectObject.argtypes, lib.SelectObject.restype = [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ
    lib.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(_BitmapInfo), wintypes.UINT]
    lib.DeleteObject.argtypes, lib.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]
    return lib


def _pillow():
    from PIL import Image, ImageGrab
    return Image, ImageGrab


# ---------- 挑視窗 ----------
def loading_probe(browser: Optional[str]) -> Optional[Callable[[], bool]]:
    return None  # Chrome、Edge 都沒有查載入狀態的介面


def _size(hwnd: int) -> Tuple[int, int]:
    rect = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(rect)):
        return 0, 0
    return rect.right - rect.left, rect.bottom - rect.top


def _shown() -> List[front.Window]:
    """看得到的 App 視窗，由前到後；不含縮到最小的、太小的、本專案自己的"""
    def usable(w: front.Window) -> bool:
        width, height = _size(w.hwnd)
        return width > _MIN_W and height > _MIN_H
    return [w for w in front.windows() if not _user32().IsIconic(w.hwnd) and not front._is_own(w.exe) and usable(w)]


def pick(scope: str, browser: Optional[str]) -> Tuple[Optional[ShotWindow], str]:
    """page → 最前面的瀏覽器視窗；screen → 整個主螢幕；都沒說 → 最前面的視窗。找不到視窗回原因，不改截螢幕"""
    if scope == "screen":
        return None, ""
    owners = [browser] if browser in front.BROWSERS else front.BROWSERS
    try:
        found = [(w, front.app_name(w.exe)) for w in _shown()]
    except OSError as e:
        return None, f"讀不到視窗（{e}）"
    for w, name in found:
        if scope != "page" or name in owners:
            return ShotWindow(w.hwnd, name, " ".join(w.title.split())), ""
    if scope == "page":
        return None, f"找不到 {'、'.join(owners)} 的視窗（沒開或縮到最小）"
    return None, "找不到可以看的視窗"


# ---------- 截圖 ----------
def _print_window(hwnd: int):
    """請視窗把自己畫到記憶體 → Pillow 圖片；失敗拋 OSError"""
    u, g = _user32(), _gdi32()
    before = u.SetThreadDpiAwarenessContext(_DPI_PER_MONITOR_V2)  # 不同縮放比例的螢幕都用實際像素，不然會截到一角
    screen = memory = bitmap = None
    try:
        width, height = _size(hwnd)
        if width <= 0 or height <= 0:
            raise OSError("視窗已經關閉")
        screen = u.GetDC(None)
        memory, bitmap = g.CreateCompatibleDC(screen), g.CreateCompatibleBitmap(screen, width, height)
        if not memory or not bitmap:
            raise OSError("系統沒有足夠的記憶體截圖")
        old = g.SelectObject(memory, bitmap)
        drawn = u.PrintWindow(hwnd, memory, _PW_RENDERFULLCONTENT)
        g.SelectObject(memory, old)  # GetDIBits 要求點陣圖不在 DC 裡
        info = _BitmapInfo(ctypes.sizeof(_BitmapInfo), width, -height, 1, 32)  # 高度是負的＝由上到下
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not drawn or g.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(info), 0) != height:
            raise OSError("視窗不讓別的程式截圖")
    finally:
        if bitmap:
            g.DeleteObject(bitmap)
        if memory:
            g.DeleteDC(memory)
        if screen:
            u.ReleaseDC(None, screen)
        if before:
            u.SetThreadDpiAwarenessContext(before)
    return _pillow()[0].frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)


def _is_black(image) -> bool:
    """中間八成全是純黑：內容沒畫出來（受保護的影片、還沒畫過的視窗），標題列可能還在"""
    w, h = image.size
    return all(high == 0 for _, high in image.crop((w // 10, h // 10, w - w // 10, h - h // 10)).getextrema())


def take(window: Optional[ShotWindow], path: Path) -> Tuple[bool, str, Optional[ShotWindow]]:
    try:
        if window is None:
            image = _pillow()[1].grab()  # 只有主螢幕；Pillow 自己處理縮放比例
        elif _user32().IsHungAppWindow(window.id):  # PrintWindow 會一直等對方回應
            return False, "視窗沒有回應", window
        else:
            image = _print_window(window.id)
            if _is_black(image):
                return False, "視窗內容是全黑的", window
        image.convert("RGB").save(path, "BMP")
    except (OSError, ImportError) as e:
        return False, str(e), window
    return True, "", window


def shrink(source: Path, target: Path, max_px: int) -> Tuple[bool, str]:
    try:
        with _pillow()[0].open(source) as image:
            image.thumbnail((max_px, max_px))
            image.save(target, "BMP")
    except (OSError, ImportError) as e:
        return False, str(e)
    return True, ""


def to_jpeg(source: Path, target: Path, quality: int) -> bool:
    try:
        with _pillow()[0].open(source) as image:
            image.save(target, "JPEG", quality=quality)
    except (OSError, ImportError):
        return False
    return True
