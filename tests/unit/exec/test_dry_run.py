"""dry-run 測試環境（tests/support/dry_run.py，ADR 0037）：工具只記錄不執行、底層安全網擋下、離開後全部還原。離線、假本機 LLM"""
import subprocess
import sys

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.chat import memory
from mac_ai.router.exec import actions, exec_context, system_tools
from mac_ai.router.state import prefs_db
from mac_ai.router.macos import native, proc
from support.dry_run import dry_run
from support.fakes.llm import FakeLLM, tc

DIM = {"direction": "down", "steps": 3}


class Spy(list):
    """真的底層函式的替身：被呼叫就記下來（dry-run 裡應該 0 次）"""

    def __call__(self, *a, **kw):
        self.append(a)
        return subprocess.CompletedProcess(a[0] if a else [], 0, "", "") if self.kind == "run" else (True, "")

    def __init__(self, kind):
        super().__init__()
        self.kind = kind


def _install_spies(monkeypatch):
    run, popen, prun = Spy("run"), Spy("run"), Spy("proc")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    real = proc._run
    for mod in [m for n, m in list(sys.modules.items()) if n.startswith("mac_ai") and m is not None]:
        if mod.__dict__.get("_run") is real:
            monkeypatch.setattr(mod, "_run", prun)
    return run, popen, prun


def test_records_tools_and_args_and_nothing_real_runs(monkeypatch, native_calls):
    run_spy, popen_spy, proc_spy = _install_spies(monkeypatch)
    FakeLLM(by_text={"螢幕太亮了": [tc("adjust_screen_brightness", DIM)]}).install(monkeypatch)
    with dry_run() as run:
        out1 = r.process_voice_command("打開小算盤")
        out2 = r.process_voice_command("開 Chrome，螢幕太亮了")
    assert run.calls == [("control_mac_app", {"app_name": "Calculator", "action": "open"}),
                         ("control_mac_app", {"app_name": "Google Chrome", "action": "open"}),
                         ("adjust_screen_brightness", DIM)]
    assert [s["status"] for s in out1["steps"] + out2["steps"]] == ["ok", "ok", "ok"]
    assert out2["steps"][1]["logs"][-1].endswith("✅ [dry-run] adjust_screen_brightness(direction=down, steps=3)")
    assert run_spy == [] and popen_spy == [] and proc_spy == [] and native_calls == []  # 真的底層呼叫 0 次


def test_safety_net_blocks_a_path_that_bypasses_the_recorder(monkeypatch, native_calls):
    run_spy, popen_spy, proc_spy = _install_spies(monkeypatch)
    with dry_run() as run:
        res = system_tools.control_mac_app("Safari")  # 直接呼叫工具本體（不經 run_tool）
        native.post_key(121)
        ctx = r.ExecContext()
        front = exec_context.front_context(ctx)
        popen_refused = False
        try:
            subprocess.Popen(["open", "-a", "Safari"])
        except OSError:
            popen_refused = True
    assert res.startswith(("❌", "⚠️")) and front is None and popen_refused
    assert any(b.startswith("proc._run open -a Safari") for b in run.blocked) and "native.post_key 121" in run.blocked
    assert run_spy == [] and popen_spy == [] and proc_spy == [] and native_calls == []


def test_chat_reply_runs_for_real_so_needs_cloud_still_works(monkeypatch):
    FakeLLM(plan=[tc("chat_reply")]).install(monkeypatch)
    with dry_run() as run:
        out = r.process_voice_command("今天好累喔")
    (step,) = out["steps"]
    assert run.calls == [] and step["needs_cloud"] is True and out["replies"] == [r.slow_path.NO_CLOUD_REPLY.format("今天好累喔")]


def test_everything_is_restored_after_leaving(monkeypatch):
    run_spy, popen_spy, proc_spy = _install_spies(monkeypatch)
    before = {n: getattr(actions, n) for n in ("control_mac_app", "web_search_or_open_url", "browser_tab", "open_project", "read_screen")}
    funcs, local_tools = dict(actions.AVAILABLE_FUNCTIONS), dict(actions.LOCAL_TOOLS)
    store, music_db, post_key, logs = memory.STORE, prefs_db.MUSIC_DB, native.post_key, (config.COMMAND_LOG, config.LATENCY_LOG)
    with dry_run() as run:
        tmp = run.tmp
        assert tmp.exists() and memory.STORE is not store and prefs_db.MUSIC_DB.path.parent == tmp
        assert str(config.COMMAND_LOG).startswith(str(tmp)) and actions.LOCAL_TOOLS["find_file"] is not local_tools["find_file"]
        assert actions.AVAILABLE_FUNCTIONS["chat_reply"] is funcs["chat_reply"]
    assert {n: getattr(actions, n) for n in before} == before and actions.AVAILABLE_FUNCTIONS == funcs and actions.LOCAL_TOOLS == local_tools
    assert subprocess.run is run_spy and subprocess.Popen is popen_spy and proc._run is proc_spy and system_tools._run is proc_spy
    assert memory.STORE is store and prefs_db.MUSIC_DB is music_db and native.post_key is post_key
    assert (config.COMMAND_LOG, config.LATENCY_LOG) == logs and not tmp.exists()


def test_restored_even_when_the_body_raises(monkeypatch):
    original = actions.control_mac_app
    try:
        with dry_run():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert actions.control_mac_app is original
