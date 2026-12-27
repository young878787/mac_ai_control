"""工具調用語料（tests/support/corpus/tool_corpus.py）的離線鎖定：真雲端的 bench/tool_calls.py 用同一份。黑箱（dry-run）執行，不動 Mac"""
import importlib
import threading

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.exec import actions
from mac_ai.router.llm import cloud_client
from mac_ai.router.osapi import front as os_front
from mac_ai.router.text import context
from mac_ai.router.web import search_client
from support.corpus import tool_corpus as tc
from support.dry_run import dry_run
from support.expect import fast_matches
from support.fakes.cloud import message, tc as tool_call


@pytest.fixture
def box(monkeypatch, cloud):
    """黑箱＋雲端可用：命中 Fast Path 的句子一次雲端都不該呼叫"""
    with dry_run() as run:
        monkeypatch.setattr(search_client, "available", lambda: True)
        monkeypatch.setattr(os_front, "read_front", lambda: context.FrontContext("Safari", "browser", 4242))
        monkeypatch.setattr(os_front, "read_host", lambda name: "")
        yield run
    assert cloud.requests == []


@pytest.mark.parametrize("text, want", tc.FAST, ids=[t for t, _ in tc.FAST])
def test_fast_runs_exactly_these_tools_without_cloud(box, text, want):
    out = r.process_voice_command(text)
    assert box.calls == want and box.blocked == []
    assert "slow" not in [s["kind"] for s in out["steps"]]


@pytest.mark.parametrize("state, text, want", tc.STATEFUL, ids=[t for _, t, _ in tc.STATEFUL])
def test_stateful_fast_follows_the_previous_answer(box, state, text, want):
    with tc.prepared(state):
        r.process_voice_command(text)
    assert box.calls == want and box.blocked == []


@pytest.mark.parametrize("case", tc.AGENT, ids=[c.text for c in tc.AGENT])
def test_agent_cases_are_not_taken_by_fast_path(case):
    """Fast Path 接走的話就測不到 Agent；混合與封鎖句的前半由 Fast Path 做"""
    hits = [bool(m) for m in fast_matches(case.text)]
    assert not all(hits) and any(hits) == (case.group in ("混合", "封鎖"))


def test_every_tool_and_front_action_has_a_case():
    fast = {n for _, want in tc.FAST for n, _ in want} | {n for _, _, want in tc.STATEFUL for n, _ in want}
    assert fast | {"read_screen"} == set(actions.LOCAL_TOOLS) | set(actions.AVAILABLE_FUNCTIONS)  # 看畫面只由 Agent 做（ADR 0042）
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in cloud_client.agent_tools(True, "chat")}
    assert {c.tool for c in tc.AGENT if c.tool} == set(tools)
    ids = {o[1]["id"] for c in tc.AGENT for step in c.want for o in step if o[0] == "front_action"}
    assert ids == set(tools["front_action"]["properties"]["id"]["enum"])


@pytest.mark.parametrize("calls, problem", [
    ([("set_system_volume", {"level": 20}), ("control_mac_app", {"app_name": "Music", "action": "open"})], None),
    ([("set_system_volume", {"level": 20})], "沒做到：control_mac_app"),
    ([("set_system_volume", {"level": 25}), ("control_mac_app", {"app_name": "Music", "action": "open"})], "沒做到：set_system_volume"),
    ([("set_system_volume", {"level": 20}), ("control_mac_app", {"app_name": "Music", "action": "open"}), ("web_answer", {"query": "x"}),
      ("front_action", {"id": "save"})], "多做了：front_action"),
])
def test_judge(calls, problem):
    case = next(c for c in tc.AGENT if c.text.startswith("幫我把聲音關小到二十"))
    assert tc.judge(calls, case) == problem


def test_windows_corpus_only_changes_platform_words():
    """bench --platform windows 用的語料：句數、分組、工具都一樣，只換 Safari、Dock 的說法"""
    mac, windows = tc.on_platform(False), tc.on_platform(True)
    assert [len(x) for x in mac] == [len(x) for x in windows] and mac[2] is tc.AGENT
    assert [(c.group, c.tool) for c in mac[2]] == [(c.group, c.tool) for c in windows[2]]
    changed = [w.text for m, w in zip(mac[2], windows[2]) if m.text != w.text]
    assert changed == ["Edge 占太多記憶體了，幫我結束它", "這個視窗先縮到工作列去好了"]
    assert "Safari" not in repr(windows) and {c.front for c in windows[2]} == {"Microsoft Edge", tc.VSCODE, tc.TERMINAL}


def _bench(monkeypatch, name):
    monkeypatch.syspath_prepend(str(config.ROOT / "bench"))
    monkeypatch.setattr("sys.argv", ["bench"])
    monkeypatch.setattr(config, "CLOUD_NO_CACHE", config.CLOUD_NO_CACHE)  # 量測腳本會直接打開它，測試結束要還原
    return importlib.import_module(name)


def test_bench_survives_a_cloud_call_that_never_returns(monkeypatch, cloud):
    """2026-12-27 的真雲端比較整批當掉：有一次呼叫在等待上限內沒回來。要記成沒做完，已經跑完的句子不能跟著不見"""
    bench = _bench(monkeypatch, "chat_dispatch")
    monkeypatch.setattr(bench, "DRAIN_S", 0.2)
    release, answer = threading.Event(), cloud_client._post

    def post(url, key, body, timeout):
        if body["messages"][0]["content"] == cloud_client.agent_prompt():
            release.wait(10)
        return answer(url, key, body, timeout)

    monkeypatch.setattr(cloud_client, "_post", post)
    with bench.Session() as s:
        row = s.say("單一工具", "這個視窗先縮到 Dock 去好了")
        assert (row["drained"], row["agent_ms"], row["calls"]) == (False, [], []) and "沒回來" in row["errors"]
        assert all(t.cancel_requested for t in s.runner.tm._tasks.values())  # 晚回來也不能算到下一句
        release.set()


# ---------- bench compare：只花必要的雲端呼叫 ----------
def test_compare_covers_every_tool_that_differs_between_platforms():
    def by_name(schemas):
        return {t["function"]["name"]: t for t in schemas}
    mac, windows = by_name(cloud_client.CLOUD_TOOLS), by_name(cloud_client.WINDOWS_CLOUD_TOOLS)
    wanted = [o for i in tc.COMPARE for step in tc.AGENT[i].want for o in step]
    assert {n for n in mac if mac[n] != windows[n]} <= {n for n, _ in wanted}
    assert ("front_action", {"id": "fullscreen"}) in wanted  # front_action 只有這個操作的說明不同
    assert len(tc.COMPARE) == len(set(tc.COMPARE)) == 12


def test_plan_calls_the_cloud_once_per_sentence_and_saves_each_row(monkeypatch, cloud, tmp_path):
    """前景回話、旁白、重新規劃都不花錢：做完會有旁白的、工具被拒要重新規劃的、看畫面要接著規劃的，都只有一次"""
    bench = _bench(monkeypatch, "tool_calls")
    sent = []

    def post(url, key, body, timeout):
        assert body["messages"][0]["content"] == cloud_client.agent_prompt()
        text = body["messages"][1]["content"]
        sent.append(text)
        name, args = (("read_screen", {}) if "網頁" in text else ("control_mac_app", {"app_name": "沒有這個", "action": "open"}) if "刪掉" in text
                      else ("control_mac_app", {"app_name": "Calculator", "action": "open"}))
        return {"choices": [{"message": message([tool_call(name, args)]), "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 7}}

    monkeypatch.setattr(cloud_client, "_post", post)
    cases = [i for i in tc.COMPARE if any(w in tc.AGENT[i].text for w in ("計算機", "網頁", "刪掉"))]
    rows = bench.run_plan(cases, 2, tmp_path / "x.jsonl")
    assert len(sent) == len(rows) == 6 and {r["cloud_calls"] for r in rows} == {1}
    assert [r["problem"] for r in rows] == [None] * 6  # 被拒的那句什麼都沒做，正是期望的
    assert rows[0]["plan"]["calls"][0]["name"] == "control_mac_app" and rows[0]["plan"]["usage"] == {"prompt_tokens": 7}
    assert len((tmp_path / "x.jsonl").read_text(encoding="utf-8").splitlines()) == 6


@pytest.mark.parametrize("fail, calls", [(True, 1), (False, 4)])
def test_plan_stops_paying_after_a_cloud_error_or_too_many_misses(monkeypatch, cloud, tmp_path, fail, calls):
    bench = _bench(monkeypatch, "tool_calls")
    sent = []

    def post(url, key, body, timeout):
        sent.append(1)
        if fail:
            raise OSError("timed out")
        return {"choices": [{"message": message("不做"), "finish_reason": "stop"}]}

    monkeypatch.setattr(cloud_client, "_post", post)
    bench.run_plan(tc.COMPARE, 1, tmp_path / "x.jsonl", max_misses=3)
    assert len(sent) == calls


def _fake_run(wrong, broken=()):
    """wrong：{(平台, 第幾個句子): 答錯幾次}；回傳 run 與累計呼叫數"""
    left, asked = dict(wrong), []

    def run(platform, cases, rounds, max_misses):
        rows = []
        for _ in range(rounds):
            for i in cases:
                asked.append(platform)
                bad = left.get((platform, i), 0) > 0
                if bad:
                    left[platform, i] -= 1
                rows.append({"platform": platform, "case": i, "text": "", "calls": [], "plan": {}, "blocked": [], "drained": True, "cloud_calls": 1,
                             "problem": "沒做到" if bad else None, "errors": ["逾時"] if (platform, i) in broken else []})
                if rows[-1]["errors"] or (max_misses is not None and sum(bool(r["problem"]) for r in rows) > max_misses):
                    return rows
        return rows
    return run, asked


C = tc.COMPARE


@pytest.mark.parametrize("wrong, broken, ok, calls", [
    ({}, (), True, 12),  # 全對：不用跑 macOS 版
    ({("windows", C[0]): 1, ("macos", C[0]): 1}, (), True, 17),  # 2/3 對 2/3
    ({("windows", C[0]): 1}, (), False, 17),  # 2/3 對 3/3
    ({("windows", i): 3 for i in C[:3]} | {("macos", i): 3 for i in C[:3]}, (), True, 27),  # 最多就是 27 次
    ({("windows", i): 1 for i in C[:4]}, (), False, 4),  # 第 4 句答錯就停
    ({}, {("windows", C[2])}, False, 3),  # 沒得到答案：停下來，不當成答錯
    ({("windows", C[0]): 1}, {("macos", C[0])}, False, 13),
])
def test_compare_spends_only_what_the_result_needs(monkeypatch, wrong, broken, ok, calls):
    bench = _bench(monkeypatch, "tool_calls")
    run, asked = _fake_run(wrong, broken)
    assert bench.compare(run)[1] is ok and len(asked) == calls <= bench.COMPARE_MAX_CALLS == 27
