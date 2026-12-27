"""osapi：依平台選實作，兩個平台對上是同一組函式"""
import importlib
import inspect
import pkgutil
import sys
import types

import pytest

from mac_ai import config
from mac_ai.router import osapi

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
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.WinDLL 只有 Windows 有")
def test_unmocked_windows_calls_are_blocked(windows, _guard_real_os):
    from mac_ai.router.windows import apps, front
    assert front.read_front() is None and apps.scan_installed() is None  # 照產品的失敗處理走
    assert any("user32" in b for b in _guard_real_os) and any("comtypes" in b for b in _guard_real_os), _guard_real_os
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
