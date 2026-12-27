"""睡眠、鎖定、防止睡眠（osapi.power 的 Windows 實作）。"""
import ctypes
import functools
import threading
from ctypes import wintypes
from typing import List, Optional, Tuple

_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED, _ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
_TOKEN_ADJUST_PRIVILEGES, _TOKEN_QUERY, _SE_PRIVILEGE_ENABLED = 0x20, 0x8, 0x2
_START_TIMEOUT_S = 2.0


class _Luid(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]


class _TokenPrivileges(ctypes.Structure):
    _fields_ = [("count", wintypes.DWORD), ("luid", _Luid), ("attributes", wintypes.DWORD)]


@functools.lru_cache(maxsize=None)
def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.GetCurrentProcess.restype = wintypes.HANDLE
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    lib.SetThreadExecutionState.argtypes, lib.SetThreadExecutionState.restype = [wintypes.DWORD], wintypes.DWORD
    return lib


@functools.lru_cache(maxsize=None)
def _advapi32():
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    lib.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_Luid)]
    lib.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TokenPrivileges), wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    return lib


def _last_error() -> str:
    return f"系統錯誤 {ctypes.get_last_error()}"


def _enable_shutdown_privilege() -> bool:
    """睡眠需要關機權限（一般使用者本來就有，只是預設沒啟用）"""
    token, luid, a = wintypes.HANDLE(), _Luid(), _advapi32()
    if not a.OpenProcessToken(_kernel32().GetCurrentProcess(), _TOKEN_ADJUST_PRIVILEGES | _TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        if not a.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid)):
            return False
        wanted = _TokenPrivileges(1, luid, _SE_PRIVILEGE_ENABLED)
        ctypes.set_last_error(0)
        return bool(a.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), 0, None, None)) and ctypes.get_last_error() == 0
    finally:
        _kernel32().CloseHandle(token)


def sleep() -> Tuple[bool, str]:
    """進入睡眠（不是休眠）。這個呼叫會等到電腦醒來才返回"""
    try:
        if not _enable_shutdown_privilege():
            return False, "沒有睡眠需要的權限"
        ok = ctypes.WinDLL("powrprof", use_last_error=True).SetSuspendState(False, False, False)
    except OSError as e:
        return False, str(e)[:120]
    return (True, "") if ok else (False, _last_error())


def lock() -> Tuple[bool, str]:
    """鎖定是非同步的：成功只代表系統收到要求"""
    try:
        ok = ctypes.WinDLL("user32", use_last_error=True).LockWorkStation()
    except OSError as e:
        return False, str(e)[:120]
    return (True, "已送出鎖定要求") if ok else (False, _last_error())


# ---------- 防止睡眠 ----------
class _Awake:
    """專屬執行緒持有清醒要求：SetThreadExecutionState 跟著執行緒走，執行緒或助手結束，系統就恢復原本的睡眠設定"""

    def __init__(self, seconds: int):
        self._seconds, self._stop, self._ready = seconds, threading.Event(), threading.Event()
        self._held: List[bool] = []
        self._thread = threading.Thread(target=self._hold, name="keep-awake", daemon=True)

    def _hold(self) -> None:
        try:
            self._held.append(bool(_kernel32().SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED)))
        except OSError:
            self._held.append(False)
        self._ready.set()
        if self._held[0]:
            self._stop.wait(self._seconds)
            _kernel32().SetThreadExecutionState(_ES_CONTINUOUS)

    def start(self) -> bool:
        self._thread.start()
        return self._ready.wait(_START_TIMEOUT_S) and self._held[0]

    def stop(self) -> bool:
        running = self._thread.is_alive()
        self._stop.set()
        self._thread.join(_START_TIMEOUT_S)
        return running


_awake: Optional[_Awake] = None  # command_worker 單執行緒，不用鎖


def start_awake(seconds: int) -> Tuple[bool, str]:
    global _awake
    holder = _Awake(seconds)
    if not holder.start():
        holder.stop()
        return False, "系統沒有接受防止睡眠的要求"
    _awake = holder
    return True, ""


def stop_awake() -> bool:
    global _awake
    holder, _awake = _awake, None
    return holder.stop() if holder is not None else False
