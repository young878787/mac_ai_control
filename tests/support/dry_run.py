"""dry-run 測試環境（ADR 0037；計畫 docs/plans/completed/2026-12-03-companion-chat.md §6.2）。只在測試與 bench 用，產品程式沒有任何 dry-run 分支。

模型呼叫與路由是真的（Fast Path、前景 Chat、背景 Agent、validate_calls、工具名稱封鎖、記憶、run_tool → _dispatch）；
只有工具函式換成記錄器：記下工具名稱與參數，回 `✅ [dry-run] 工具(參數)`
底層的安全網（subprocess.run／Popen、proc._run、native 的對外函式、系統 DLL 與 comtypes／winrt／Pillow）一律擋下並記錄，萬一有路徑繞過記錄器也不會動到這台電腦；
讀前景也會被擋，這時對象退回預設。資料庫與紀錄檔指到暫存資料夾，離開時刪除並還原所有替換。

    with dry_run() as run:
        process_voice_command("打開小算盤")
    run.calls    # [("control_mac_app", {"app_name": "Calculator", "action": "open"})]
    run.blocked  # 安全網擋下的底層呼叫（只看、不執行）
"""
import contextlib
import importlib
import inspect
import pkgutil
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple
from unittest import mock

from mac_ai import config, db
from mac_ai.router.chat import memory
from mac_ai.router.exec import actions
from mac_ai.router.state import prefs_db
from mac_ai.router.intent import catalog
from mac_ai.router.macos.base import native, proc
from mac_ai.router.text import normalize
from support import native_guard
from mac_ai.router import macos
from mac_ai.router import pipeline  # noqa: F401  先載入整條管線（含 local_actions 登錄 LOCAL_TOOLS、各工具模組的 _run），替換才蓋得到

for _m in pkgutil.iter_modules(macos.__path__):  # osapi 用到才載入：先全部載入，不然替換期間才載入的模組會一直拿著假的 _run
    importlib.import_module(f"mac_ai.router.macos.{_m.name}")

DISPATCH_NAMES = ("control_mac_app", "web_search_or_open_url", "browser_tab", "open_project", "read_screen")  # actions._dispatch 直接以同名引用呼叫的工具
NATIVE_RETURNS = {"trusted": False, "window_op": "blocked", "press_menu": ("blocked", ""), "button_label": None,
                  "press_button": "blocked", "press_button_in_window": "blocked", "post_media_key": "blocked", "post_key": "blocked"}


@dataclass
class DryRun:
    calls: List[Tuple[str, dict]] = field(default_factory=list)  # 記錄器收到的工具呼叫（工具名稱, 參數）
    blocked: List[str] = field(default_factory=list)  # 安全網擋下的底層呼叫
    tmp: Optional[Path] = None

    def names(self, start: int = 0) -> List[str]:
        return [n for n, _ in self.calls[start:]]


def _brief(args: tuple) -> str:
    first = args[0] if args else ""
    return " ".join(str(x) for x in first[:3]) if isinstance(first, (list, tuple)) else str(first)[:40]


def _recorder(run: DryRun, name: str, func: Callable) -> Callable[..., str]:
    sig = inspect.signature(func)
    var_kw = next((p.name for p in sig.parameters.values() if p.kind is p.VAR_KEYWORD), None)

    def record(*a, **kw) -> str:
        try:
            args = dict(sig.bind_partial(*a, **kw).arguments)
        except TypeError:
            args = {"args": list(a), **kw}
        args.update(args.pop(var_kw, None) or {})
        args.pop("ctx", None)
        run.calls.append((name, args))
        return f"✅ [dry-run] {name}({', '.join(f'{k}={v}' for k, v in args.items())})"
    return record


def _blocker(run: DryRun, label: str, ret: Callable) -> Callable:
    def blocked(*a, **kw):
        run.blocked.append(f"{label} {_brief(a)}".strip())
        return ret(*a, **kw)
    return blocked


def _refuse_popen(*a, **kw):
    raise OSError("dry-run：子程序被擋下")


@contextlib.contextmanager
def dry_run() -> Iterator[DryRun]:
    run = DryRun(tmp=Path(tempfile.mkdtemp(prefix="dry_run_")))
    music_db = db.MusicDb(run.tmp / "music.sqlite3")  # 不啟動：conn() 是 None，不讀不寫任何偏好（與資料庫還沒準備好時相同）
    with contextlib.ExitStack() as stack:
        patch = lambda target, name, value: stack.enter_context(mock.patch.object(target, name, value))  # noqa: E731
        # 工具 → 記錄器
        for name in DISPATCH_NAMES:
            patch(actions, name, _recorder(run, name, getattr(actions, name)))
        stack.enter_context(mock.patch.dict(actions.AVAILABLE_FUNCTIONS, {
            n: _recorder(run, n, f) for n, f in actions.AVAILABLE_FUNCTIONS.items()}))
        stack.enter_context(mock.patch.dict(actions.LOCAL_TOOLS, {n: _recorder(run, n, f) for n, f in actions.LOCAL_TOOLS.items()}))
        # 安全網：底層一律擋下並記錄
        patch(subprocess, "run", _blocker(run, "subprocess.run", lambda cmd, *a, **kw: subprocess.CompletedProcess(cmd, 1, "", "dry-run 擋下")))
        patch(subprocess, "Popen", _blocker(run, "subprocess.Popen", _refuse_popen))
        real_run = proc._run
        for mod in [m for n, m in list(sys.modules.items()) if n.startswith("mac_ai") and m is not None]:
            if mod.__dict__.get("_run") is real_run:  # 用 from proc import _run 引用的模組各自要換
                patch(mod, "_run", _blocker(run, "proc._run", lambda *a, **kw: (False, "dry-run 擋下")))
        for name, ret in NATIVE_RETURNS.items():
            patch(native, name, _blocker(run, f"native.{name}", lambda *a, _ret=ret, **kw: _ret))
        native_guard.install(patch, run.blocked, subprocesses=False)
        # 狀態與檔案：暫存、每次全新
        patch(prefs_db, "MUSIC_DB", music_db)
        patch(memory, "STORE", memory.MemoryStore())
        patch(catalog, "DEFAULT", catalog.Catalog())
        patch(normalize, "NORMALIZE_LOG", run.tmp / "logs" / "normalize.jsonl")
        patch(config, "LATENCY_LOG", run.tmp / "logs" / "latency.jsonl")
        patch(config, "COMMAND_LOG", run.tmp / "logs" / "commands.jsonl")
        try:
            yield run
        finally:
            music_db.close()
            shutil.rmtree(run.tmp, ignore_errors=True)
