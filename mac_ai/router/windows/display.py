"""螢幕亮度與深色模式（osapi.display 的 Windows 實作）。設定後都讀回確認，不支援就如實回報。"""
import ctypes
import functools
import time
from ctypes import wintypes
from typing import Callable, List, Optional, Tuple

from mac_ai.router.windows import front

_STEP_PERCENT = 100 / 16  # 和 macOS 的亮度鍵一樣，16 格走完全範圍
_READBACK_TRIES, _READBACK_WAIT_S = 4, 0.05  # DDC/CI 寫入後螢幕要一點時間才讀得到新值
_THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_THEME_VALUES = ("AppsUseLightTheme", "SystemUsesLightTheme")
_HWND_BROADCAST, _WM_SETTINGCHANGE, _SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
_BROADCAST_TIMEOUT_MS = 100  # 每個視窗最多等這麼久
_MONITORENUMPROC = ctypes.CFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


class _PhysicalMonitor(ctypes.Structure):
    _fields_ = [("handle", wintypes.HANDLE), ("description", wintypes.WCHAR * 128)]


@functools.lru_cache(maxsize=None)
def _user32():
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, _MONITORENUMPROC, wintypes.LPARAM]
    lib.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    return lib


@functools.lru_cache(maxsize=None)
def _dxva2():
    lib = ctypes.WinDLL("dxva2", use_last_error=True)
    dword_p = ctypes.POINTER(wintypes.DWORD)
    lib.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR, dword_p]
    lib.GetPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR, wintypes.DWORD, ctypes.POINTER(_PhysicalMonitor)]
    lib.GetMonitorBrightness.argtypes = [wintypes.HANDLE, dword_p, dword_p, dword_p]
    lib.SetMonitorBrightness.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    lib.DestroyPhysicalMonitors.argtypes = [wintypes.DWORD, ctypes.POINTER(_PhysicalMonitor)]
    return lib


def _target(low: int, now: int, high: int, direction: str, steps: int) -> int:
    delta = (high - low) * steps * _STEP_PERCENT / 100
    return max(low, min(high, round(now + (delta if direction == "up" else -delta))))


def _settled(read: Callable[[], Optional[int]], want: int) -> bool:
    for attempt in range(_READBACK_TRIES):
        if attempt:
            # 有上限的短暫等待（最久 0.15 秒）
            # ast-grep-ignore: no-sleep-in-router
            time.sleep(_READBACK_WAIT_S)
        now = read()
        if now is not None and abs(now - want) <= 1:
            return True
    return False


# ---------- 內建螢幕：WMI ----------
def _builtin(direction: str, steps: int) -> List[bool]:
    """內建螢幕逐台調整，回每台是否成功；桌機與外接螢幕沒有這個介面，回空清單"""
    with front.com():
        from comtypes.client import CoGetObject
        try:
            wmi = CoGetObject(r"winmgmts:root\wmi", dynamic=True)
            levels = list(wmi.ExecQuery("SELECT * FROM WmiMonitorBrightness WHERE Active=TRUE"))
            methods = {m.InstanceName: m for m in wmi.ExecQuery("SELECT * FROM WmiMonitorBrightnessMethods WHERE Active=TRUE")}
        except front.COMError:
            return []
        results = []
        for level in levels:
            name, method = level.InstanceName, methods.get(level.InstanceName)
            want = _target(0, level.CurrentBrightness, 100, direction, steps)

            def read(name=name):
                return next((x.CurrentBrightness for x in wmi.ExecQuery("SELECT * FROM WmiMonitorBrightness WHERE Active=TRUE") if x.InstanceName == name), None)
            try:
                if method is not None:
                    method.WmiSetBrightness(0, want)
                results.append(method is not None and _settled(read, want))
            except front.COMError:
                results.append(False)
        return results


# ---------- 外接螢幕：DDC/CI ----------
def _ddc_read(handle: int) -> Optional[Tuple[int, int, int]]:
    low, now, high = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
    ok = _dxva2().GetMonitorBrightness(handle, ctypes.byref(low), ctypes.byref(now), ctypes.byref(high))
    return (low.value, now.value, high.value) if ok and high.value > low.value else None


def _ddc_adjust(handle: int, direction: str, steps: int) -> bool:
    level = _ddc_read(handle)
    if level is None:
        return False
    want = _target(*level, direction, steps)
    if want == level[1]:
        return True
    return bool(_dxva2().SetMonitorBrightness(handle, want)) and _settled(lambda: (_ddc_read(handle) or (0, None, 0))[1], want)


def _external(direction: str, steps: int) -> List[bool]:
    monitors: List[int] = []

    def visit(handle, *_):
        monitors.append(handle)
        return True
    _user32().EnumDisplayMonitors(None, None, _MONITORENUMPROC(visit), 0)
    results, dxva2 = [], _dxva2()
    for monitor in monitors:
        count = wintypes.DWORD()
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(monitor, ctypes.byref(count)) or not count.value:
            results.append(False)
            continue
        physical = (_PhysicalMonitor * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(monitor, count.value, physical):
            results.append(False)
            continue
        try:
            results += [_ddc_adjust(p.handle, direction, steps) for p in physical]
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, physical)
    return results


def change_brightness(direction: str, steps: int) -> Tuple[bool, str]:
    """所有螢幕一起調。內建螢幕走 WMI，其餘走 DDC/CI；一台都沒成功才算失敗"""
    try:
        builtin = _builtin(direction, steps)
        external = _external(direction, steps)
    except (OSError, ImportError, front.COMError) as e:
        return False, str(e)[:120]
    if any(builtin) and not any(external):
        external = external[len(builtin):]  # 內建螢幕也會出現在螢幕列舉裡，但沒有 DDC/CI：不重複算
    results = builtin + external
    if not any(results):
        return False, "螢幕不支援從電腦調整亮度"
    failed = results.count(False)
    return True, f"{len(results)} 台螢幕有 {failed} 台不支援" if failed else ""


# ---------- 深色模式 ----------
def set_dark_mode(on: Optional[bool]) -> Tuple[bool, str]:
    """寫使用者的主題設定並通知所有視窗（App 與系統介面一起換）。微軟沒有公開的設定 API，這是目前通用的做法"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            if on is None:
                on = bool(winreg.QueryValueEx(key, _THEME_VALUES[0])[0])  # 現在是淺色 → 開深色
            for name in _THEME_VALUES:
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(not on))
            done = all(winreg.QueryValueEx(key, name)[0] == int(not on) for name in _THEME_VALUES)
        _user32().SendMessageTimeoutW(_HWND_BROADCAST, _WM_SETTINGCHANGE, 0, "ImmersiveColorSet", _SMTO_ABORTIFHUNG, _BROADCAST_TIMEOUT_MS, None)
    except (OSError, ImportError) as e:
        return False, str(e)[:120]
    return (True, "") if done else (False, "寫入後讀回的值不一致")
