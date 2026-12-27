"""工具調用語料（tests/support/corpus/tool_corpus.py）的離線鎖定：真雲端的 bench/tool_calls.py 用同一份。黑箱（dry-run）執行，不動 Mac"""
import pytest

import mac_ai.router as r
from mac_ai.router.exec import actions
from mac_ai.router.llm import cloud_client
from mac_ai.router.osapi import front as os_front
from mac_ai.router.text import context
from mac_ai.router.web import search_client
from support.corpus import tool_corpus as tc
from support.dry_run import dry_run
from support.expect import fast_matches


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
