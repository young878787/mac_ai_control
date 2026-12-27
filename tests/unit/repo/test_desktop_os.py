"""scripts/ui/desktop_os.py 的 Windows 實作：只算指定資料夾底下的程序，數字是真的（查測試自己這個程序，唯讀）"""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

from mac_ai import config

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="用 Windows 的系統函式")


@pytest.fixture
def desktop_os():
    spec = importlib.util.spec_from_file_location("desktop_os", config.ROOT / "scripts" / "ui" / "desktop_os.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reports_this_process_with_memory_and_growing_cpu_time(desktop_os):
    folder = str(Path(sys._base_executable).resolve().parent)
    before = {pid: (rss, cpu) for pid, rss, cpu in desktop_os._windows_processes(folder)}[os.getpid()]
    sum(i * i for i in range(2_000_000))
    after = {pid: (rss, cpu) for pid, rss, cpu in desktop_os._windows_processes(folder)}[os.getpid()]
    assert before[0] > 10_000 and after[1] > before[1]


def test_other_folders_are_not_counted(desktop_os, tmp_path):
    assert desktop_os._windows_processes(str(tmp_path)) == []
