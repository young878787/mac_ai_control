"""實際執行時的 import 範圍：在乾淨的子程序裡 import，檢查 sys.modules。
import-linter 只看靜態依賴、不把父套件的 __init__ 算進去，所以熱路徑「執行時載入了什麼」要在這裡守（ADR 0029）"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

HEAVY = (
    "mac_ai.router.llm.cloud_client", "mac_ai.router.web.search_client",
    "mac_ai.router.web.weather_client", "mac_ai.router.web.youtube_client",
    "mac_ai.router.exec.actions", "mac_ai.router.local_tools.local_actions", "mac_ai.router.pipeline", "mac_ai.router.slow_path",
    "mac_ai.router.exec.exec_context", "mac_ai.router.exec.browser_tools", "mac_ai.router.exec.system_tools", "mac_ai.router.exec.screen_tools",
    "mac_ai.router.state.prefs_db", "mac_ai.router.local_tools.music_tools", "mac_ai.router.local_tools.answer_tools",
    "mac_ai.router.local_tools.front_tools", "mac_ai.router.local_tools.find_tools",
    "mac_ai.db", "sqlite3", "subprocess",
)
PLATFORM = ("mac_ai.router.osapi", "mac_ai.router.macos", "mac_ai.router.windows", "comtypes", "winrt", "PIL")
LOCAL_TOOL_NAMES = {
    "open_folder", "find_file", "pick_choice", "context_search", "front_action", "play_media", "music_replace",
    "music_feedback", "music_top", "get_weather", "remember_home", "web_answer", "open_source", "federated_search",
    "volume_step", "keep_awake",
}


def _run_python(code: str) -> str:
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _loaded_after(module: str, forbidden) -> list:
    code = (
        "import sys\n"
        "before = set(sys.modules)\n"  # 直譯器啟動時就載入的不算
        f"import {module}\n"
        f"print(','.join(sorted(m for m in {tuple(forbidden)!r} if m in sys.modules and m not in before)))\n"
    )
    out = _run_python(code)
    return out.split(",") if out else []


@pytest.mark.parametrize("module", ["mac_ai.router.text.lexicon", "mac_ai.wake", "mac_ai.router.intent.fast_path", "mac_ai.stt.completeness"])
def test_hot_path_does_not_load_clients_executors_or_platform(module):
    """catalog 的掃描由 pipeline 注入（ADR 0043），熱路徑連平台層與 subprocess 都不會載入"""
    assert _loaded_after(module, (*HEAVY, *PLATFORM)) == []


def test_pipeline_does_not_load_windows_packages():
    """Windows 專用套件用到才載入：其他平台沒裝，Windows 上也不拖慢啟動"""
    assert _loaded_after("mac_ai.router.pipeline", ("comtypes", "winrt", "PIL")) == []


@pytest.mark.parametrize("entry", ["mac_ai.router.pipeline", "mac_ai.router.slow_path"])
def test_importing_executor_entry_registers_every_local_tool(entry):
    """LOCAL_TOOLS 靠 local_actions 載入時登錄；會呼叫 run_tool 的入口模組單獨 import 時也要帶到它"""
    code = (
        f"import {entry}\n"
        "from mac_ai.router.exec.actions import LOCAL_TOOLS\n"
        "print(','.join(sorted(LOCAL_TOOLS)))\n"
    )
    assert set(_run_python(code).split(",")) == LOCAL_TOOL_NAMES
