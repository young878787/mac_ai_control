"""防止睡眠工具 keep_awake（計畫 docs/plans/active/2026-12-11-v1-live-fixes.md §2.5）。caffeinate 由 conftest 的 awake_spawns 換成假程序"""
import os
import subprocess

import pytest

from mac_ai.router.exec.system_tools import keep_awake
from mac_ai.router.macos import power as mac_power

REAL_SPAWN = mac_power._spawn_caffeinate  # 收集時還沒被 conftest 的 awake_spawns 換掉


def test_default_hour_runs_caffeinate_for_that_many_seconds(awake_spawns):
    out = keep_awake(60)
    assert [p.seconds for p in awake_spawns] == [3600]
    assert out.startswith("✅ 電腦會保持清醒到 ") and out.endswith("（1 小時）")


@pytest.mark.parametrize("minutes,text", [(90, "1 小時 30 分鐘"), (30, "30 分鐘"), (480, "8 小時")])
def test_duration_is_said_back(awake_spawns, minutes, text):
    assert keep_awake(minutes).endswith(f"（{text}）") and awake_spawns[-1].seconds == minutes * 60


def test_longer_than_the_cap_uses_the_cap_and_says_so(awake_spawns):
    out = keep_awake(600)
    assert awake_spawns[-1].seconds == 8 * 3600 and out.endswith("（8 小時，最長只能 8 小時）")


def test_saying_it_again_stops_the_old_one_and_restarts_the_timer(awake_spawns):
    keep_awake(60)
    keep_awake(120)
    assert [p.terminated for p in awake_spawns] == [True, False] and awake_spawns[-1].seconds == 7200


def test_zero_stops_it_or_says_it_was_not_running(awake_spawns):
    assert keep_awake(0) == "⏭️ 本來就沒有在防止睡眠"
    keep_awake(60)
    assert keep_awake(0) == "✅ 電腦恢復自動睡眠" and awake_spawns[0].terminated
    assert keep_awake(0) == "⏭️ 本來就沒有在防止睡眠"


def test_already_finished_caffeinate_counts_as_not_running(awake_spawns):
    keep_awake(60)
    awake_spawns[0].terminated = True  # -t 到了自己結束
    assert keep_awake(0) == "⏭️ 本來就沒有在防止睡眠"


def test_spawn_failure_is_reported(monkeypatch):
    def boom(seconds):
        raise OSError("no caffeinate")
    monkeypatch.setattr(mac_power, "_spawn_caffeinate", boom)
    assert keep_awake(60) == "❌ 防止睡眠失敗（no caffeinate）"


def test_real_spawn_runs_in_the_background_and_ends_with_the_assistant(monkeypatch):
    """_spawn_caffeinate 本身（awake_spawns 換掉的是模組屬性，這裡用收集時留下的原函式）：背景 Popen，-t 時限、
    -w 助手的 pid（助手結束時一起結束），輸出丟掉"""
    seen = {}

    def popen(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return "proc"
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert REAL_SPAWN(1800) == "proc"
    assert seen["cmd"] == ["caffeinate", "-d", "-i", "-t", "1800", "-w", str(os.getpid())]
    assert seen["kw"] == {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
