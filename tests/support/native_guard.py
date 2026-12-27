"""離線測試與 dry-run 的作業系統防護（Windows 計畫 A3）：產品程式要載入系統 DLL、comtypes／winrt／Pillow，
或經 proc 起子程序時一律擋下並記錄，不會真的開 App、送鍵、改設定或截圖。
繞過模擬介面的測試由 conftest 的 _guard_real_os 判失敗；純文字處理的 ICU 不擋。"""
import ctypes
import subprocess
import sys
from typing import Callable, List

if sys.platform == "win32":
    import winreg  # noqa: F401  先載入，下面才換得到它的寫入函式

# 拼音、簡轉繁（pinyin、hant）：純文字，不碰系統狀態
ALLOWED_DLLS = {"icu.dll", "/usr/lib/libicucore.dylib", "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"}
BLOCKED_PACKAGES = ("comtypes", "winrt", "PIL")
_WRITERS = {"os": ("startfile",), "winreg": ("SetValueEx", "SetValue", "CreateKey", "CreateKeyEx", "DeleteKey", "DeleteValue")}
_LOADERS = ("CDLL", "WinDLL", "OleDLL", "PyDLL")


class RealOsBlocked(OSError):
    """產品程式碰到真的作業系統。是 OSError：dry-run 裡走產品既有的失敗處理，不會讓整個流程中斷"""


def _caller(depth: int = 2) -> str:
    return sys._getframe(depth).f_globals.get("__name__", "")


def _refuse(blocked: List[str], label: str) -> Callable:
    def refuse(*a, **kw):
        blocked.append(label)
        raise RealOsBlocked(f"測試防護：不執行 {label}")
    return refuse


class _ImportBlocker:
    def __init__(self, blocked: List[str]):
        self.blocked = blocked

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED_PACKAGES:
            self.blocked.append(f"import {name}")
            raise ImportError(f"測試防護：不載入 {name}")
        return None


def install(patch: Callable[[object, str, object], None], blocked: List[str], subprocesses: bool = True) -> None:
    """patch(target, name, value) 由呼叫端提供（monkeypatch.setattr 或 mock.patch），離開時由它還原。
    blocked 收到每一次被擋下的操作；subprocesses=False＝子程序由呼叫端自己擋"""
    for loader in _LOADERS:
        real = getattr(ctypes, loader, None)
        if real is None:  # WinDLL、OleDLL 只有 Windows 有
            continue

        def load(name, *a, _real=real, _loader=loader, **kw):
            if _caller().startswith("mac_ai.") and str(name) not in ALLOWED_DLLS:
                blocked.append(f"{_loader} {name}")
                raise RealOsBlocked(f"測試防護：不載入 {name}")
            return _real(name, *a, **kw)
        patch(ctypes, loader, load)
    for module, names in _WRITERS.items():
        target = sys.modules.get(module)
        for name in names if target is not None else ():
            if hasattr(target, name):
                patch(target, name, _refuse(blocked, f"{module}.{name}"))
    patch(sys, "meta_path", [_ImportBlocker(blocked), *sys.meta_path])
    if subprocesses:
        real_run = subprocess.run

        def run(cmd, *a, **kw):
            if _caller() == "mac_ai.router.macos.proc":
                blocked.append("subprocess " + " ".join(str(x) for x in cmd[:3]))
                return subprocess.CompletedProcess(cmd, 1, "", "測試防護：不執行外部指令")
            return real_run(cmd, *a, **kw)
        patch(subprocess, "run", run)
