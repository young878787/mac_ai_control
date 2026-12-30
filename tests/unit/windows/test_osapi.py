"""osapi：依平台選實作，兩個平台對上是同一組函式"""
import importlib
import inspect
import pkgutil
import sys
import types

import pytest

from mac_ai import config
from mac_ai.router import osapi
from mac_ai.router.text.context import FrontContext

MODULES = [m.name for m in pkgutil.iter_modules(osapi.__path__)]


def _public(module) -> dict:
    return {n: f for n, f in vars(module).items() if inspect.isfunction(f) and f.__module__ == module.__name__ and not n.startswith("_")}


ENTRY = {name: _public(importlib.import_module(f"mac_ai.router.osapi.{name}")) for name in MODULES}  # conftest 會換掉其中幾個，載入時先記下真的


@pytest.mark.parametrize("name", MODULES)
def test_every_osapi_function_exists_on_both_platforms(name):
    entry = ENTRY[name]
    assert entry
    for platform in ("macos", "windows"):
        impl = _public(importlib.import_module(f"mac_ai.router.{platform}.{name}"))
        for func, f in entry.items():
            required = [p for p in inspect.signature(impl[func]).parameters.values() if p.default is p.empty]
            assert [p.name for p in required] == [p.name for p in inspect.signature(f).parameters.values() if p.default is p.empty], (platform, func)


@pytest.mark.parametrize("on_windows, platform", [(False, "macos"), (True, "windows")])
@pytest.mark.parametrize("name", MODULES)
def test_osapi_selects_the_implementation_when_called(monkeypatch, name, on_windows, platform):
    monkeypatch.setattr(config, "WINDOWS", on_windows)
    assert importlib.import_module(f"mac_ai.router.osapi.{name}")._impl().__name__ == f"mac_ai.router.{platform}.{name}"


# ---------- A3：繞過假的系統 API 時要被擋下 ----------
def _assert_guard_is_active(blocked):
    """先確認防護真的有效，才呼叫下面會睡眠、鎖定、改設定的入口：防護壞掉時在這裡就失敗，不會碰到系統"""
    probe = {"__name__": "mac_ai.router.probe"}
    for code in ("import ctypes; ctypes.WinDLL('user32')", "import winreg; winreg.SetValueEx(None, 'x', 0, 1, 'x')", "import comtypes"):
        blocked.clear()
        with pytest.raises((OSError, ImportError), match="測試防護"):
            exec(code, probe)  # noqa: S102
        assert blocked, code


@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.WinDLL、winreg 只有 Windows 有")
def test_unmocked_windows_calls_are_blocked(windows, monkeypatch, tmp_path, _guard_real_os):
    """每個平台入口都要有一條：直接呼叫、不換假的，必須被防護擋下並記錄"""
    from mac_ai.router.windows import apps, audio, capture, display, files, front, media, power, uia
    _assert_guard_is_active(_guard_real_os)
    for module in (apps, audio, capture, display, files, front, media, power, uia):  # 清掉快取的 DLL：先前若載入過真的，防護就攔不到
        for f in vars(module).values():
            if hasattr(f, "cache_clear"):
                f.cache_clear()
    monkeypatch.setattr(power, "_awake", None)
    home = str(tmp_path)  # 空的假家目錄
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    entry_calls = {
        "read_front": front.read_front, "scan_installed": apps.scan_installed, "open_app": lambda: apps.open_app("Notes"), "quit_app": lambda: apps.quit_app("Notes"),
        "open_with": lambda: (monkeypatch.setattr(apps, "_items", {"X": apps.StartItem("X", "x", "x.exe")}), apps.open_with("X", "p"))[1],
        "read_volume": audio.read_volume, "set_volume": lambda: audio.set_volume(1, None),
        "change_brightness": lambda: display.change_brightness("up", 1), "set_dark_mode": lambda: display.set_dark_mode(True),
        "folder_path": lambda: files.folder_path("Downloads", ""), "open_folder": lambda: files.open_folder("x"),
        "find": lambda: files.find(home, "x", [], None).paths, "open_file": lambda: files.open_file(home), "reveal": lambda: files.reveal(home),
        "run_binding": lambda: uia.run_binding(FrontContext("X", "browser", 1, 1), {"keys": ["pagedown"]}, lambda: True)[0] == "ok",
        "browser_tab": lambda: uia.browser_tab("new", None)[0] == "ok", "open_url": lambda: apps.open_url("https://x.test", None),
        "read_host": lambda: front.read_host("Google Chrome"), "now_playing": media.now_playing, "control": lambda: media.control({}, "pause", None)[0] in ("ok", "already"),
        "play_url": lambda: media.play_url("https://x.test"), "open_page": lambda: media.open_page("https://x.test"),
        "pick": lambda: capture.pick("page", None), "take": lambda: capture.take(None, tmp_path / "x"),
        "shrink": lambda: capture.shrink(tmp_path / "x", tmp_path / "y", 10), "to_jpeg": lambda: capture.to_jpeg(tmp_path / "x", tmp_path / "y", 80),
        "sleep": power.sleep, "lock": power.lock, "start_awake": lambda: power.start_awake(1),
    }
    # stop_awake 沒有清醒要求時不碰系統；can_open 只看檔名與路徑；wording、loading_probe 是固定的回答；use_yield 只登記
    assert set(entry_calls) == {f for funcs in ENTRY.values() for f in funcs} - {"stop_awake", "can_open", "wording", "loading_probe", "use_yield"}
    for name, call in entry_calls.items():
        _guard_real_os.clear()
        result = call()  # 照產品的失敗處理走，不拋例外
        assert not (result[0] if isinstance(result, tuple) else result), name
        assert _guard_real_os, name
    _guard_real_os.clear()


def test_guard_also_blocks_packages_that_are_already_loaded(monkeypatch, _guard_real_os):
    """真的 comtypes 已在 sys.modules 時，import 不會再經過 meta_path"""
    from mac_ai.router.windows import apps
    loaded = types.ModuleType("comtypes")
    loaded.__file__ = "comtypes/__init__.py"
    monkeypatch.setitem(sys.modules, "comtypes", loaded)
    assert apps.scan_installed() is None
    assert _guard_real_os == ["import comtypes"]
    _guard_real_os.clear()
