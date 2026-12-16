"""背景 Agent（計畫 docs/plans/active/v1_0_chat_agent.md §3；U1～U10，T3 的 Agent 部分）：假的 plan／preflight／execute，不碰雲端與 Mac"""
import re

import pytest

from mac_ai.router.llm import cloud_client
from mac_ai.router.background.agent import (AGENT_TOOL_SPECS, Breaker, Plan, Preflight, ThinAgentFSM, describe, safety_veto,
                                 visible_tools)
from mac_ai.router.background.tasks import EventBus, TaskManager
from support.clock import Clock

pytestmark = pytest.mark.unit

SAFARI = ("control_mac_app", {"app_name": "Safari", "action": "open"})
CHROME = ("control_mac_app", {"app_name": "Google Chrome", "action": "open"})
VOL = ("set_system_volume", {"level": 30})
SEARCH = ("web_answer", {"query": "這季新番"})
OPEN_PAGE = ("site_search", {"query": "鏈鋸人"})
SLEEP = ("system_power_action", {"action": "sleep"})


class Rig:
    """plans：每次 plan() 依序回一份（Plan 或 list）；fail：執行會失敗的 (name, app/level…) 鍵；記錄 plan 的輸入與 run_tool"""

    def __init__(self, plans, fail=(), rejected=None, origin="agent", fallback=None, veto=True, **fsm_kw):
        self.plans, self.fail, self.rejected = list(plans), set(fail), list(rejected or [])
        self.replans, self.ran, self.locks = [], [], []
        self.bus = EventBus(log=lambda m: None)
        if veto:
            self.bus.register_veto("safety", 0, safety_veto)
        self.tm = TaskManager(self.bus, clock=Clock(0.0))
        self.events = []
        self.bus.register("record", 50, lambda e, t: self.events.append(e))
        self.task = self.tm.create("原句", origin=origin)
        self.fsm = ThinAgentFSM(self.task, self.tm, self.plan, self.preflight, self.execute, fallback=fallback, locks=self.lock, **fsm_kw)

    def plan(self, task, replan):
        self.replans.append(replan)
        p = self.plans.pop(0)
        return p if isinstance(p, Plan) else Plan(list(p), "tool_calls", 100)

    def preflight(self, task, calls):
        bad = self.rejected.pop(0) if self.rejected else {}
        return Preflight([c for i, c in enumerate(calls) if i not in bad], bad)

    def execute(self, task, name, args):
        self.ran.append((name, args))
        ok = (name, str(args)) not in self.fail
        return ok, ("✅ 結果文字" if ok else "❌ 失敗")

    def lock(self, resources):
        import contextlib
        self.locks.append(resources)
        return contextlib.nullcontext()

    def run(self, limit=30):
        for _ in range(limit):
            if self.fsm.done:
                break
            self.fsm.tick()
        return self

    @property
    def kinds(self):
        return [e.kind for e in self.events]


def failing(call):
    return (call[0], str(call[1]))


# ---------- U1～U8 ----------
def test_u1_three_steps_all_succeed():
    rig = Rig([[SAFARI, VOL, CHROME]]).run()
    assert rig.kinds == ["created", "planned", "step", "step", "step", "succeeded"] and len(rig.replans) == 1
    assert rig.ran == [SAFARI, VOL, CHROME] and rig.task.state == "succeeded"
    assert [e.step for e in rig.events[1:5]] == [(0, 3), (1, 3), (2, 3), (3, 3)]
    assert rig.events[-1].fact == "打開了 Safari；把音量調到 30；打開了 Google Chrome"
    assert rig.task.calls == [(*SAFARI, True), (*VOL, True), (*CHROME, True)]
    assert rig.locks == [frozenset({"apps"}), frozenset({"system"}), frozenset({"apps"})]


def test_tick_advances_one_unit_at_a_time():
    rig = Rig([[SAFARI, VOL]])
    rig.fsm.tick()
    assert rig.kinds[-1] == "planned" and rig.ran == []
    rig.fsm.tick()
    assert rig.ran == [SAFARI] and not rig.fsm.done
    rig.fsm.tick()
    assert rig.fsm.done and rig.kinds[-1] == "succeeded"
    rig.fsm.tick()
    assert len(rig.events) == 5


def test_u2_eight_steps_run_six():
    calls = [("set_system_volume", {"level": i}) for i in range(8)]
    rig = Rig([calls]).run()
    assert len(rig.ran) == 6 and rig.task.extra["truncated"] == 2 and rig.task.state == "succeeded"


def test_u3_rejected_step_runs_nothing_and_replans_with_the_reason():
    rig = Rig([[SAFARI, SLEEP], [SAFARI]], rejected=[{1: "電源工具不能用"}]).run()
    assert rig.kinds[:4] == ["created", "planned", "preflight_rejected", "replanning"]
    first_try = rig.replans[1]
    assert first_try.calls == [SAFARI, SLEEP] and first_try.observations == ["沒有執行", "被拒絕：電源工具不能用"]
    assert rig.ran == [SAFARI] and rig.task.state == "succeeded"


def test_u4_failed_step_stops_the_rest_and_the_replan_sees_every_step():
    rig = Rig([[SAFARI, CHROME, VOL], [("control_mac_app", {"app_name": "Firefox", "action": "open"}), VOL]],
              fail=[failing(CHROME)]).run()
    assert rig.ran[:2] == [SAFARI, CHROME] and VOL not in rig.ran[:3]
    replan = rig.replans[1]
    assert replan.calls == [SAFARI, CHROME, VOL]
    assert replan.observations == ["打開了 Safari", "沒能打開 Google Chrome", "沒有執行"]
    assert "step_failed" in rig.kinds and rig.task.state == "succeeded" and rig.fsm.plans == 2
    assert rig.task.calls[1] == (*CHROME, False)


def test_u5_failing_again_after_the_replan_fails_the_task():
    rig = Rig([[CHROME], [CHROME, VOL]], fail=[failing(CHROME)]).run()
    assert rig.task.state == "failed" and rig.task.extra["fail_reason"] == "step" and rig.fsm.plans == 2
    assert rig.events[-1].fact == "沒能打開 Google Chrome；沒能打開 Google Chrome" and VOL not in rig.ran


def test_failed_step_with_an_empty_replan_is_still_a_failure():
    rig = Rig([[CHROME], []], fail=[failing(CHROME)]).run()
    assert rig.task.state == "failed" and rig.kinds[-1] == "failed"


def test_u6_length_runs_nothing():
    rig = Rig([Plan([SAFARI], "length", 4096)]).run()
    assert rig.ran == [] and rig.task.state == "failed" and rig.task.extra["fail_reason"] == "length"


def test_u6_over_budget_never_replans():
    rig = Rig([Plan([CHROME], "tool_calls", 8001), [VOL]], fail=[failing(CHROME)]).run()
    assert rig.fsm.plans == 1 and rig.task.extra["fail_reason"] == "budget" and rig.task.state == "failed"


def test_u7_repeats_inside_one_plan_are_collapsed_instead_of_failing():
    # 2026-12-16 R0：「調亮 3 格」排三次，第 3 步被斷路器擋下、整個任務判失敗（螢幕其實調亮兩次）→ 規劃時就丟掉多的
    rig = Rig([[VOL, VOL, VOL, SAFARI]]).run()
    assert rig.ran == [VOL, VOL, SAFARI] and rig.task.kind == "succeeded" and rig.task.extra["collapsed"] == 1
    assert rig.events[1].kind == "planned" and rig.events[1].step == (0, 3)


def test_u7_same_call_a_third_time_across_a_replan_still_trips_before_running():
    rig = Rig([[VOL], [VOL], [VOL]], fail=[failing(VOL)], max_replans=2).run()  # 失敗後每次重新規劃都排同一步：跨計畫的重複照舊熔斷
    assert rig.ran == [VOL, VOL] and rig.task.extra["fail_reason"] == "repeat" and rig.task.state == "failed"


def test_collapse_keeps_non_consecutive_repeats():
    rig = Rig([[VOL, SAFARI, VOL, VOL, VOL]]).run()
    assert rig.ran == [VOL, SAFARI, VOL, VOL] and rig.task.extra["collapsed"] == 1


def test_breaker_only_counts_consecutive_repeats():
    b = Breaker(repeat_limit=3)
    assert all(b.allow(*c) for c in (VOL, VOL, SAFARI, VOL, VOL)) and not b.allow(*VOL)


@pytest.mark.parametrize("after", [0, 1, 2])
def test_u8_cancel_stops_before_the_next_tick(after):
    rig = Rig([[SAFARI, VOL]])
    for _ in range(after):
        rig.fsm.tick()
    ran, plans = len(rig.ran), len(rig.replans)
    rig.tm.cancel(rig.task.id)
    rig.run()
    assert rig.task.state == "cancelled" and len(rig.ran) == ran and len(rig.replans) == plans
    assert rig.events[-1].fact == ("打開了 Safari" if after == 2 else None)


# ---------- 空計畫、資訊採集斷點 ----------
def test_empty_plan_is_empty_and_fallback_steps_run_instead():
    assert Rig([[]]).run().kinds[-1] == "empty"
    rig = Rig([[]], fallback=lambda t: [("read_screen", {})]).run()
    assert rig.ran == [("read_screen", {})] and rig.kinds.count("planned") == 1


def test_rejected_then_empty_replan_is_empty():
    rig = Rig([[SLEEP], []], rejected=[{0: "電源工具不能用"}]).run()
    assert rig.ran == [] and rig.kinds[-1] == "empty" and rig.task.state == "succeeded"


def test_all_blocked_steps_are_empty():
    rig = Rig([[SAFARI]], rejected=[{}])
    rig.preflight = lambda task, calls: Preflight([])
    rig.fsm._preflight = rig.preflight
    assert rig.run().kinds[-1] == "empty" and rig.ran == []


def test_plan_ending_at_web_answer_replans_once_with_the_result():
    rig = Rig([[SEARCH], [OPEN_PAGE]]).run()
    assert rig.replans[1].calls == [SEARCH] and rig.replans[1].observations == ["✅ 結果文字"]
    assert rig.ran == [SEARCH, OPEN_PAGE] and rig.task.state == "succeeded"
    assert "reply" not in rig.task.extra  # web_answer 不是最後一步：結果走 Chat，不直接送查詢的回答
    assert rig.kinds.count("replanning") == 1


def test_web_answer_with_nothing_more_to_do_succeeds_after_the_replan():
    rig = Rig([[SEARCH], []]).run()
    assert rig.task.state == "succeeded" and rig.kinds[-1] == "succeeded" and rig.fsm.plans == 2
    assert rig.task.extra["reply"] == "✅ 結果文字"  # web_answer 是最後一步：結果直接送


def test_the_single_replan_is_not_spent_twice():
    rig = Rig([[SEARCH], [SEARCH]]).run()
    assert rig.fsm.plans == 2 and rig.task.state == "succeeded" and rig.ran == [SEARCH, SEARCH]


def test_plan_errors_fail_the_task():
    rig = Rig([])
    rig.fsm._plan = lambda task, replan: (_ for _ in ()).throw(cloud_client.CloudError("逾時"))
    rig.run()
    assert rig.task.state == "failed" and rig.task.extra["fail_reason"] == "plan_error"


# ---------- T3（Agent 部分）：safety 否決 → 這一步算失敗、不呼叫 run_tool ----------
def test_chat_origin_power_tool_is_vetoed_and_never_runs():
    rig = Rig([[SLEEP], [SLEEP]], origin="chat").run()
    assert rig.ran == [] and rig.task.state == "failed" and rig.task.extra["fail_reason"] == "vetoed"
    assert rig.task.calls == [] and "這個任務不能用 system_power_action" in rig.replans[1].observations[0]


def test_blocked_tool_is_vetoed_even_if_preflight_let_it_through():
    rig = Rig([[("dark_mode", {"action": "dark_mode_on"})], []])
    rig.task.extra["blocked"] = frozenset({"system_power_action"})
    rig.run()
    assert rig.ran == [] and rig.task.state == "failed"


def test_veto_outside_the_current_step():
    rig = Rig([[SAFARI]])
    assert safety_veto(rig.task, "control_mac_app", {}) == "control_mac_app 不是目前這一步"  # 還在規劃
    rig.fsm.tick()
    assert safety_veto(rig.task, "set_system_volume", {}) == "set_system_volume 不是目前這一步"
    assert safety_veto(rig.task, "control_mac_app", {}) is None


# ---------- U9：visible_tools ----------
@pytest.mark.parametrize("web", [True, False])
def test_u9_visible_tools_by_phase(web):
    names = {t["function"]["name"] for t in cloud_client.agent_tools(web)}
    assert visible_tools("planning", web=web) == names == set(AGENT_TOOL_SPECS) - ({"web_answer"} if not web else set())
    assert visible_tools("planning", "chat", web=web) == names - {"system_power_action"}
    assert visible_tools("executing", step_tool="front_action", web=web) == {"front_action"}
    assert visible_tools("executing", "chat", step_tool="system_power_action", web=web) == frozenset()
    assert visible_tools("done", web=web) == frozenset()


# ---------- U10：describe ----------
SAMPLES = {
    "control_mac_app": [{"app_name": "Safari", "action": "open"}, {"app_name": "Safari", "action": "quit"}],
    "set_system_volume": [{"level": 30}, {"mute": True}, {"mute": False}],
    "adjust_screen_brightness": [{"direction": "up", "steps": 3}, {"direction": "down", "steps": 16}],
    "system_power_action": [{"action": "sleep"}, {"action": "lock_screen"}],
    "dark_mode": [{"action": a} for a in ("dark_mode_on", "dark_mode_off", "toggle_dark_mode")],
    "web_search_or_open_url": [{"query": "https://evil.test/a?b=1"}],
    "site_search": [{"query": "巴哈 鏈鋸人"}],
    "front_action": [{"id": "page_forward"}, {"id": "nope"}],
    "open_project": [{"project_name": "mac_ai_control"}],
    "read_screen": [{}],
    "web_answer": [{"query": "/Users/owo/secret"}],
}


@pytest.mark.parametrize("name", sorted(AGENT_TOOL_SPECS))
def test_u10_every_template_hides_urls_paths_and_status_marks(name):
    for args in SAMPLES[name]:
        for ok in (True, False):
            fact = describe(name, args, ok)
            assert fact and not re.search(r"http|/Users/|~/|✅|❌|⚠|\{", fact), (name, args, ok, fact)
            assert fact.startswith("沒能") != ok


def test_describe_examples():
    assert describe("front_action", {"id": "page_forward"}, True).startswith("對目前的視窗做了「")
    assert describe("system_power_action", {"action": "sleep"}, True) == "讓電腦睡著了"
    assert describe("set_system_volume", {"mute": True}, False) == "沒能把聲音關掉"
    assert {n for n, s in AGENT_TOOL_SPECS.items() if s.yield_to_replan} == {"read_screen", "web_answer"}


# ---------- 期限搶先結束（計畫 2026-12-15-chat-agent-handoff S-4：task_runner 在 FSM 之外判 FAILED） ----------
def test_plan_returning_after_the_task_was_failed_outside_stops_quietly():
    rig = Rig([[SAFARI]])
    real = rig.plan

    def late(task, replan):
        rig.tm.transition(task, "failed", fact=None)  # 規劃期間期限到了
        return real(task, replan)
    rig.fsm._plan = late
    rig.run()
    assert rig.fsm.done and rig.ran == [] and rig.task.state == "failed"
    assert [e.kind for e in rig.events] == ["created", "failed"]


def test_step_finishing_after_the_task_was_failed_outside_is_recorded_without_transitions():
    rig = Rig([[SAFARI, VOL]])
    real = rig.execute

    def late(task, name, args):
        rig.tm.transition(task, "failed", fact=None)
        return real(task, name, args)
    rig.fsm.tick()  # 規劃
    rig.fsm._execute = late
    rig.run()
    assert rig.fsm.done and rig.ran == [SAFARI] and rig.task.calls == [(*SAFARI, True)]
    assert [e.kind for e in rig.events][-1] == "failed"


# ---------- 動作帳的比對（計畫 2026-12-15-chat-agent-handoff §3.5 W-2、X-1） ----------
from mac_ai.router.background.agent import opposite_action, same_action  # noqa: E402

QUIT = ("control_mac_app", {"app_name": "safari", "action": "quit"})


@pytest.mark.parametrize("a, b, same, opposite", [
    (SAFARI, ("control_mac_app", {"app_name": "safari", "action": "open"}), True, False),  # App 名稱不分大小寫
    (SAFARI, QUIT, False, True),
    (SAFARI, ("control_mac_app", {"app_name": "Notes", "action": "quit"}), False, False),  # 不同對象
    (("dark_mode", {"action": "dark_mode_on"}), ("system_power_action", {"action": "dark_mode_on"}), True, False),  # Agent 與前景的深色模式
    (("dark_mode", {"action": "dark_mode_on"}), ("system_power_action", {"action": "dark_mode_off"}), False, True),
    (("set_system_volume", {"mute": True}), ("set_system_volume", {"mute": False}), False, True),
    (VOL, ("set_system_volume", {"mute": True}), False, False),  # 音量大小不算相反
    (("adjust_screen_brightness", {"direction": "up", "steps": 3}), ("adjust_screen_brightness", {"direction": "down", "steps": 1}), False, True),
    (("adjust_screen_brightness", {"direction": "up", "steps": 3}), ("adjust_screen_brightness", {"direction": "up", "steps": 1}), False, False),
    (SEARCH, SEARCH, True, False),
])
def test_same_and_opposite_actions(a, b, same, opposite):
    assert same_action(a, b) is same and same_action(b, a) is same
    assert opposite_action(a, b) is opposite and opposite_action(b, a) is opposite


def test_skipped_steps_are_not_run_not_failures_and_the_rest_continues():
    skip = {SAFARI[0] + "Safari": "打開了 Safari（剛剛已經做過，沒有重做）"}
    rig = Rig([[SAFARI, VOL]], skip=lambda t, n, a: skip.get(n + str(a.get("app_name", "")))).run()
    assert rig.ran == [VOL] and rig.task.kind == "succeeded"
    assert [c[0] for c in rig.task.calls] == ["set_system_volume"]  # 略過的不進 calls
    assert rig.task.fact == "打開了 Safari（剛剛已經做過，沒有重做）；把音量調到 30"
