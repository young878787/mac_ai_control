"""雲端實測（-m cloud）也要套用系統防護（tests/conftest.py 的 _guard_real_os）：Windows 的操作不經子程序，只換掉 subprocess.run 擋不住。
另開一個 pytest 用真的 conftest 跑探針；探針只用不存在的 DLL 與指令，防護失效時也不會動到這台電腦，也不連網。"""
import os
import re
import subprocess
import sys

from mac_ai import config

PROBE = '''
import ctypes

import pytest

from mac_ai.router.macos.base import proc

pytestmark = pytest.mark.cloud
LOAD = "import ctypes; ctypes.CDLL('mac-ai-no-such.dll')"


def as_product(code):
    exec(code, {"__name__": "mac_ai.router.probe"})


def test_blocked_and_recorded(_guard_real_os):
    with pytest.raises(OSError):
        as_product(LOAD)
    assert proc._run(["mac-ai-no-such-command"])[0] is False
    assert _guard_real_os == ["CDLL mac-ai-no-such.dll", "subprocess mac-ai-no-such-command"]
    _guard_real_os.clear()


def test_bypass_fails_the_test():
    with pytest.raises(OSError):
        as_product(LOAD)


@pytest.mark.real_os
def test_real_os_is_exempt(_guard_real_os):
    with pytest.raises(OSError):
        as_product(LOAD)
    assert _guard_real_os == []
'''


def test_cloud_tests_are_guarded_unless_marked_real_os(tmp_path):
    probe = tmp_path / "test_probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(config.ROOT), str(config.ROOT / "tests")]), "PYTHONIOENCODING": "utf-8"}
    out = subprocess.run([sys.executable, "-m", "pytest", "-c", str(config.ROOT / "pytest.ini"), "-p", "conftest", "-p", "no:cacheprovider",
                          "-m", "cloud", "-rA", str(probe)],
                         cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    report = out.stdout + out.stderr
    assert "3 passed, 1 error" in report, report  # 三個都跑完；繞過的那個在收尾時判失敗
    assert re.search(r"^ERROR .*::test_bypass_fails_the_test\b", report, re.M), report
