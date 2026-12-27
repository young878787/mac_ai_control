"""開發腳本把結果導到檔案或管線時一律是 UTF-8：Windows 預設跟著系統編碼（繁中是 cp950），印 ✓、▶ 會直接出錯"""
import os
import subprocess
import sys

import pytest

from mac_ai import config

SCRIPTS = sorted(p for d in ("scripts", "scripts/ui", "bench") for p in (config.ROOT / d).glob("*.py")
                 if '__name__ == "__main__"' in p.read_text(encoding="utf-8")) + [config.ROOT / "build_vocab.py", config.ROOT / "mac_ai/db/rebuild.py"]


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_entry_point_switches_stdout_to_utf8(path):
    entry = path.read_text(encoding="utf-8").split('if __name__ == "__main__":\n')[1]
    assert entry.lstrip().startswith('sys.stdout.reconfigure(encoding="utf-8"')


def test_output_is_utf8_whatever_the_system_encoding_is():
    env = {**os.environ, "PYTHONIOENCODING": "ascii"}
    p = subprocess.run([sys.executable, str(config.ROOT / "scripts" / "acceptance.py"), "--help"], env=env, capture_output=True, timeout=30)
    assert p.returncode == 0 and "驗收" in p.stdout.decode("utf-8")
