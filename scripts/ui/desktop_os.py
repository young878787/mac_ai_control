"""桌面驗收腳本要向作業系統問的事：前景 App、桌面角色全部程序的記憶體與 CPU 時間。只讀，不改任何狀態。"""
import re
import subprocess
from typing import List, Tuple

from mac_ai import config

_ELECTRON = config.UI_DIR / "node_modules" / "electron" / "dist"


def frontmost_app() -> str:
    if config.WINDOWS:
        from mac_ai.router.windows import front
        w = front.foreground()
        return front.app_name(w.exe) if w else ""
    out = subprocess.run(["osascript", "-e", 'tell application "System Events" to get name of first process whose frontmost is true'],
                         capture_output=True, text=True, timeout=10)
    return out.stdout.strip()


def _parse_cputime(text: str) -> float:
    seconds = 0.0
    for p in text.split(":"):
        seconds = seconds * 60 + float(p)
    return seconds


def electron_processes() -> List[Tuple[int, int, float]]:
    """回傳 [(pid, rss_kb, cpu_seconds)]：桌面角色的 Electron 全部程序（主程序與各 Helper）"""
    if config.WINDOWS:
        return _windows_processes(str(_ELECTRON))
    out = subprocess.run(["ps", "-axo", "pid=,rss=,cputime=,command="], capture_output=True, text=True, timeout=10).stdout
    rows = []
    marker = str(_ELECTRON / "Electron.app")
    for line in out.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)", line)
        if m and marker in m.group(4):
            rows.append((int(m.group(1)), int(m.group(2)), _parse_cputime(m.group(3))))
    return rows


def _windows_processes(folder: str) -> List[Tuple[int, int, float]]:
    """執行檔在 folder 底下的程序。記憶體是工作集（和工作管理員的「工作集」相同，共用的部分每個程序都算）"""
    import ctypes
    from ctypes import wintypes

    class Memory(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
            "peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    pids, used = (wintypes.DWORD * 8192)(), wintypes.DWORD()
    k.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used))
    rows = []
    for pid in pids[:used.value // 4]:
        handle = wintypes.HANDLE(k.OpenProcess(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if not k.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)) or not path.value.lower().startswith(folder.lower()):
                continue
            memory, times = Memory(cb=ctypes.sizeof(Memory)), [ctypes.c_ulonglong() for _ in range(4)]  # 建立、結束、核心、使用者（100 ns）
            if k.K32GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb) and k.GetProcessTimes(handle, *map(ctypes.byref, times)):
                rows.append((pid, memory.rss // 1024, (times[2].value + times[3].value) / 1e7))
        finally:
            k.CloseHandle(handle)
    return rows
