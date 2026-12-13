"""volume_step（相對音量，計畫 docs/plans/completed/2026-12-03-fastpath-coverage.md E5）：用假的 _run 驗證逾時、0～100 夾限、靜音處理與讀不到音量；
本機工具：只有 Fast Path 呼叫，LLM 看不到"""
import pytest

import mac_ai.router as r
from mac_ai.config import VOLUME_STEP
from mac_ai.router.exec import actions, system_tools
from mac_ai.router.local_tools import local_actions
from mac_ai.router.exec.exec_context import EXTERNAL_TIMEOUT_S
from mac_ai.router.exec.system_tools import volume_step


def settings(volume, muted=False):
    """osascript「get volume settings」的實際輸出格式"""
    return f"output volume:{volume}, input volume:75, alert volume:100, output muted:{'true' if muted else 'false'}"


@pytest.fixture
def osa(monkeypatch):
    """假的 _run：第一個呼叫（讀）回 osa.read，其餘（寫）回 osa.write；osa.calls 記錄 (指令, 逾時)"""
    class Osa:
        read = (True, settings(50))
        write = (True, "")
        calls: list = []

    fake = Osa()
    fake.calls = []

    def run(cmd, timeout=None):
        fake.calls.append((cmd, timeout))
        return fake.read if len(fake.calls) == 1 else fake.write

    monkeypatch.setattr(system_tools, "_run", run)
    return fake


def written(osa):
    """寫入的 AppleScript（第二個呼叫）"""
    return osa.calls[1][0][-1]


def test_step_is_ten_percent_points():
    assert VOLUME_STEP == 10


@pytest.mark.parametrize("direction,current,target", [
    ("up", 50, 60), ("down", 50, 40),
    ("up", 95, 100), ("down", 5, 0),          # 夾在 0～100
    ("up", 100, 100), ("down", 0, 0),         # 已在頭尾：照樣成功，不超出
])
def test_volume_step_moves_by_one_step_and_clamps(osa, direction, current, target):
    osa.read = (True, settings(current))
    res = volume_step(direction)
    assert res.startswith("✅") and written(osa).splitlines()[0] == f"set volume output volume {target}"
    assert all(timeout == EXTERNAL_TIMEOUT_S for _, timeout in osa.calls)  # 外部指令一律設逾時（紅線 12）


def test_volume_step_edge_message_says_already_at_the_limit(osa):
    osa.read = (True, settings(100))
    assert "已經是最大" in volume_step("up")
    osa.calls.clear()
    osa.read = (True, settings(0))
    assert "已經是最小" in volume_step("down")


def test_up_while_muted_also_unmutes(osa):
    osa.read = (True, settings(30, muted=True))
    res = volume_step("up")
    assert written(osa).splitlines() == ["set volume output volume 40", "set volume output muted false"]
    assert res.startswith("✅") and "已取消靜音" in res


def test_down_while_muted_keeps_muted(osa):
    osa.read = (True, settings(30, muted=True))
    volume_step("down")
    assert written(osa) == "set volume output volume 20"          # 沒有任何 muted 指令


def test_up_while_not_muted_does_not_touch_mute(osa):
    volume_step("up")
    assert "muted" not in written(osa)


@pytest.mark.parametrize("out", [
    "output volume:missing value, input volume:75, alert volume:100, output muted:missing value",   # HDMI、部分藍牙
    "", "garbage",
])
def test_no_volume_control_is_an_error_and_writes_nothing(osa, out):
    osa.read = (True, out)
    res = volume_step("up")
    assert res.startswith("❌") and len(osa.calls) == 1


def test_read_failure_is_an_error_and_writes_nothing(osa):
    osa.read = (False, "逾時 15s（可能在等待授權對話框）")
    res = volume_step("down")
    assert res.startswith("❌") and "逾時" in res and len(osa.calls) == 1


def test_write_failure_is_an_error(osa):
    osa.write = (False, "boom")
    assert volume_step("up").startswith("❌")


def test_unknown_direction_runs_nothing(osa):
    assert volume_step("sideways").startswith("⚠️") and osa.calls == []


# ---------- 登錄與整條流程 ----------
def test_registered_as_local_tool_and_invisible_to_llm():
    assert actions.LOCAL_TOOLS["volume_step"] is local_actions.volume_step and "volume_step" not in actions.AVAILABLE_FUNCTIONS
    assert "volume_step" not in {t["function"]["name"] for t in r.TOOLS_SCHEMA}
    assert r.validate_tool_call("volume_step", {"direction": "up"})[1] == "未知工具：volume_step"


@pytest.mark.parametrize("text,target", [("大聲一點", 60), ("小聲一點", 40)])
def test_fast_path_runs_volume_step(osa, text, target):
    out = r.process_voice_command(text)
    assert [s["kind"] for s in out["steps"]] == ["fast"] and out["steps"][0]["status"] == "ok"
    assert written(osa).splitlines()[0] == f"set volume output volume {target}"


def test_failed_volume_step_is_reported_as_failure(osa):
    osa.read = (True, "output volume:missing value, output muted:missing value")
    out = r.process_voice_command("大聲一點")
    assert out["steps"][0]["status"] == "exec_failed"
