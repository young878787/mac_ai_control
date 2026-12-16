"""主測試：Agent 整套三案例（計畫 docs/plans/active/v1_0_chat_agent.md §10.0；案例在 support/corpus/agent_main_cases.py）。
- 前提檢查：每句的 Fast Path 命中、守門、動作詞、任務意圖鎖在案例的 pre 欄位（不符時換句子，不改預期）
- M-nocloud：沒有雲端時，三案例每一句的回覆與工具呼叫等於現行版本的基線 fixtures/agent_main/nocloud_baseline.json（北極星）。
  基線只在實作前用現行程式錄一次：AGENT_MAIN_RECORD=1 pytest tests/flow/agent/test_agent_main.py -k nocloud；之後只比對，要重錄先列差異給使用者確認
- M-off：有雲端（劇本雲端 Cloud：依 system 與場景分流，回案例的 agent／chat 欄）的整套案例；背景用 ManualRunner 手動推進（trigger 欄的時序）
全部在 dry-run 測試環境（工具只記錄、底層安全網擋下並記錄），不動 Mac。"""
import json
import os
from pathlib import Path

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.chat import companion, memory
from mac_ai.router.text.normalize import normalize_utterance as norm
from support.corpus.agent_main_cases import CASES, pre_check
from support.fakes.cloud_script import Script
from support.dry_run import dry_run
from support.fakes.llm import FakeLLM, message, tc

BASELINE = Path(__file__).resolve().parents[2] / "fixtures" / "agent_main" / "nocloud_baseline.json"
TEXT_TURNS = [t for turns in CASES.values() for t in turns if t.text]


@pytest.mark.parametrize("turn", TEXT_TURNS, ids=[t.id for t in TEXT_TURNS])
def test_pre_check_is_locked(turn):
    assert pre_check(turn.text) == turn.pre


def _local(turns):
    """假本機 LLM：依規劃請求 user 訊息的第一段（Slow Path 那段原句）回案例的 local；本機聊天不該發生"""
    plans = {t.pre.slow: t.local for t in turns if t.text and t.local is not None}

    def plan(messages):
        slow = messages[-1]["content"].split("\n\n", 1)[0]
        return [tc(n, a) for n, a in plans[slow]] or {"content": "（本機沒選工具）"}
    return FakeLLM(plan=plan, chat="本機聊天（不該發生）")


def run_nocloud(case: int, monkeypatch, front) -> list:
    turns = CASES[case]
    llm = _local(turns).install(monkeypatch)
    out = []
    with dry_run() as run:
        for t in (t for t in turns if t.text):
            front(t.front)
            start = len(run.calls)
            res = r.process_voice_command(t.text)
            out.append({"id": t.id, "text": t.text, "replies": res["replies"], "calls": [[n, a] for n, a in run.calls[start:]]})
        assert run.blocked == []  # G12：安全網沒有擋下任何真的 open／osascript／子程序／native
    assert llm.chats == []
    return out


@pytest.mark.parametrize("case", sorted(CASES))
def test_nocloud_matches_baseline(case, monkeypatch, front):
    got = run_nocloud(case, monkeypatch, front)
    if os.environ.get("AGENT_MAIN_RECORD") == "1":
        data = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
        data[str(case)] = got
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return
    assert got == json.loads(BASELINE.read_text(encoding="utf-8"))[str(case)]


# ---------- M-off：有雲端的整套案例 ----------
def scene_of(body) -> str:
    user = body["messages"][1]["content"]
    return next(k for k, v in companion.SCENES.items() if v.split("{")[0] in user)


class Cloud:
    """劇本雲端：Agent 依啟動那一句（user 訊息第一段）回案例 agent 欄的計畫（第 1 次、重新規劃依序）；
    Chat 依場景回目前這一輪（沒有就往前找）的 chat 欄；before[場景] 在回傳前先跑（例如先讓背景跑完）"""
    def __init__(self, turns):
        self.turns = list(turns)
        self.plans = {t.pre.slow: list(t.agent) for t in turns if t.agent}
        self.at = 0
        self.bodies = {"agent": [], "chat": [], "answer": []}
        self.scenes, self.misses, self.before = [], [], {}

    def __call__(self, body):
        kind = Script.kind(body)
        self.bodies[kind].append(body)
        if kind == "agent":
            key = body["messages"][1]["content"].split("\n\n", 1)[0]
            if key not in self.plans:
                self.misses.append(("agent", key))
            plans = self.plans.get(key)
            return message(plans.pop(0)) if plans else {"content": ""}  # 用完＝空計畫
        if kind == "answer":
            self.misses.append(("answer", body))
            return {"content": "劇本沒有"}
        scene = scene_of(body)
        self.scenes.append((self.turns[self.at].id, scene))
        if scene in self.before:
            self.before.pop(scene)()
        text = next((t.chat[scene] for t in reversed(self.turns[:self.at + 1]) if scene in t.chat), None)
        if text is None:
            self.misses.append((self.turns[self.at].id, scene))
            return {"content": "劇本沒有這句"}
        return {"content": text}


class Main:
    """一個案例的 M-off 執行：say(輪) 送一句並記下這一輪新增的工具呼叫、雲端請求、事件"""
    def __init__(self, case, monkeypatch, cloud, runner, front, run):
        self.turns = {t.id: t for t in CASES[case]}
        self.llm = _local(CASES[case]).install(monkeypatch)
        monkeypatch.setenv("BRAVE_API_KEY", "BSA-TEST-x")  # web_answer 看得到（記錄器不會真的搜尋）
        config.reset_env_cache()
        self.cloud = cloud.reply = Cloud(CASES[case])
        self.runner, self.front, self.run = runner, front, run
        self.mark()

    def mark(self):
        self._calls, self._events = len(self.run.calls), len(self.runner.events)
        self._bodies = {k: len(v) for k, v in self.cloud.bodies.items()}
        self._local = len(self.llm.plans) + len(self.llm.chats)

    def say(self, tid: str) -> dict:
        t = self.turns[tid]
        self.cloud.at = list(self.turns).index(tid)
        self.front(t.front)
        self.mark()
        return r.process_voice_command(t.text) if t.text else {}

    def calls(self):
        return self.run.calls[self._calls:]

    def local(self) -> int:
        return len(self.llm.plans) + len(self.llm.chats) - self._local

    def bodies(self, kind):
        return self.cloud.bodies[kind][self._bodies[kind]:]

    def events(self, kind):
        return [e for e in self.runner.events[self._events:] if e.get("type") == kind]

    def narrations(self):
        return [(e["scene"], tuple(sorted(e["task_ids"]))) for e in self.events("narration")]

    def task(self, n):
        return next(t for t in self.runner.tasks if t.id == n)

    def chat_user(self, i=-1):
        return self.bodies("chat")[i]["messages"][1]["content"]


def tool_names(body) -> set:
    return {t["function"]["name"] for t in body.get("tools") or []}


def fast_only(m: Main, out: dict, tools) -> None:
    """G11：Fast 句只做 Fast Path 的事：工具與參數相同，本機 0、雲端 0、不開口、不建立任務"""
    assert [tuple(c) for c in m.calls()] == list(tools)
    assert all(m.bodies(k) == [] for k in ("agent", "chat", "answer")) and m.local() == 0
    assert m.events("task") == [] and m.events("narration") == []
    assert out["steps"] and all(s.get("kind") == "fast" for s in out["steps"]) and out["replies"] == []


@pytest.fixture
def main_env(monkeypatch, cloud, runner, front):
    def start(case):
        stack = dry_run()
        run = stack.__enter__()
        main = Main(case, monkeypatch, cloud, runner, front, run)
        main.close = lambda: stack.__exit__(None, None, None)
        return main
    made = []
    yield lambda case: made.append(start(case)) or made[-1]
    for m in made:
        m.close()
    for m in made:
        assert m.run.blocked == []  # G12：安全網沒有擋下任何真的 open／osascript／子程序／native
        assert m.cloud.misses == []  # 每一次雲端請求都在劇本裡


def test_case_1_chat_task_fast_status_thanks_and_reference(main_env):
    m = main_env(1)
    out = m.say("1-1")  # 純聊天也跑 Agent 第一關（計畫 2026-12-15-chat-agent-handoff Q8）
    assert out["replies"] == [m.turns["1-1"].chat["reply"]] and m.calls() == [] and m.task(1).origin == "chat"
    assert len(m.bodies("chat")) == 1 and len(memory.STORE.chat_turns()) == 1
    m.runner.finish()
    assert m.task(1).kind == "empty" and len(m.bodies("agent")) == 1 and m.narrations() == [] and m.calls() == []

    out = m.say("1-2")
    assert out["replies"] == [m.turns["1-2"].chat["reply"]] and out["steps"][0]["lane"] == "chat_agent"
    task1 = m.task(2)
    assert task1.origin == "chat" and not task1.done and m.calls() == []  # G8：前景回來時任務還沒任何終態、什麼都沒做

    m.runner.step()  # task_step(2, 1)：規劃好 → 做完第 1 步
    m.runner.step()
    assert task1.step == (1, 3)
    out = m.say("1-3")
    fast_only(m, out, m.turns["1-3"].expect.tools)
    assert task1.state == "running" and task1.step == (1, 3)

    out = m.say("1-4")
    assert out["replies"] == [m.turns["1-4"].chat["status"]]
    assert m.bodies("agent") == [] and m.calls() == []
    assert "那件事正在做第 2 步（共 3 步）" in m.chat_user()  # 做完 1 步 → 正在做第 2 步

    m.say("1-5")
    m.runner.finish()
    assert m.narrations() == [("result", (2,))]
    assert task1.kind == "succeeded" and [c[0] for c in m.calls()] == ["adjust_screen_brightness", "control_mac_app"]
    assert [(n, ok) for n, _, ok in task1.calls] == [("set_system_volume", True), ("adjust_screen_brightness", True), ("control_mac_app", True)]
    assert m.events("narration")[0]["text"] == m.turns["1-5"].chat["result"]

    out = m.say("1-6")
    assert out["replies"] == [m.turns["1-6"].chat["reply"]]
    assert m.chat_user().count("剛剛背景裡「那幫我弄一個適合讀書的環境」那件事收工了") == 1
    assert [x["user_text"] for x in memory.STORE.chat_turns()] == [norm(m.turns[t].text) for t in ("1-1", "1-2", "1-6")]
    m.runner.finish()
    assert m.task(3).origin == "chat" and m.task(3).kind == "empty" and m.narrations() == [] and m.calls() == []

    out = m.say("1-7")
    assert out["replies"] == [m.turns["1-7"].chat["reply"]]
    m.runner.finish()
    assert m.narrations() == [("result", (4,))] and m.task(4).kind == "succeeded"
    assert m.calls() == [("control_mac_app", {"app_name": "Music", "action": "quit"})]
    (plan,) = m.bodies("agent")
    user = plan["messages"][1]["content"]
    assert "那幫我弄一個適合讀書的環境" in user and "Safari" in user  # 任務 #2 的事實與 1-3 的 Safari 紀錄
    assert norm(m.turns["1-6"].text) in user and norm(m.turns["1-1"].text) not in user  # 最多 2 句使用者原句
    chat_texts = [v for t in m.turns.values() for v in t.chat.values()]
    assert not any(text in user for text in chat_texts)  # G1：不含任何 Chat 輸出


def test_case_2_promise_mixed_slow_cancel_fast_and_safety(main_env):
    m = main_env(2)
    out = m.say("2-1")  # 前景 Chat 先回：有提議的台詞記在任務上
    assert out["replies"] == [m.turns["2-1"].chat["reply"]] and out["steps"][0]["lane"] == "chat_agent"
    assert out["steps"][0]["proposal"] == "kept"
    m.runner.run()
    m.runner.narrate()
    task1 = m.task(1)
    assert task1.origin == "chat" and task1.state == "succeeded" and task1.kind == "empty"
    first, second = (b["messages"][1]["content"] for b in m.bodies("agent"))
    assert "## 它剛提議" not in first and "## 它剛提議\n" + m.turns["2-1"].chat["reply"] in second
    assert m.narrations() == [] and m.events("task") == []  # 第二關也 EMPTY：不更正；排出步驟前沒有 task 事件
    (row,) = memory.STORE.action_history()  # Chat 提議過卻沒動：寫一筆 empty，Chat 之後看得到（§3.6）
    assert m.calls() == [] and row["status"] == "empty" and row["intent"] == m.turns["2-1"].text

    m.runner.finish()
    out = m.say("2-2")
    assert out["replies"] == [m.turns["2-2"].chat["opening"]]
    assert m.calls() == [m.turns["2-2"].expect.tools[0]]  # 前段 Safari 只 1 次
    task2 = m.task(2)
    assert task2.origin == "agent" and "control_mac_app" in task2.extra["blocked"] and not task2.done
    t0 = m.runner.fake_clock.now
    m.runner.step()  # 規劃
    m.runner.step()  # 第 1 步
    assert task2.step[0] == 1
    m.runner.narrate(now=t0 + max(config.AGENT_SLOW_S, config.NARRATE_TASK_GAP_S))
    assert m.narrations() == [("slow", (2,))]
    assert {n for n, _ in m.calls()} <= {"control_mac_app", "web_answer"}  # 後段沒明說開 → 開網頁類 0 次

    out = m.say("2-3")
    assert out["replies"] == [m.turns["2-3"].chat["cancelled"]]
    m.runner.finish()
    assert task2.state == "cancelled" and m.calls() == [] and m.narrations() == []
    empty, row = [x for x in memory.STORE.action_history() if x["origin"] == "task"]  # 2-1 的 empty＋這一筆
    assert empty["status"] == "empty" and row["status"] == "cancelled" and [c[0] for c in row["calls"]] == ["web_answer"]
    assert task2.extra["retry_of"] is task1  # 2-1 沒做成、沒有任務在跑：2-2 帶「上次沒做成」給 Agent 判斷（這次做的是新的事）

    out = m.say("2-4")
    assert out["replies"] == [m.turns["2-4"].chat["reply"]] and m.cloud.scenes[-1] == ("2-4", "reply")
    assert m.task(3).origin == "chat" and m.events("task") == [] and m.calls() == []
    m.runner.finish()
    assert m.task(3).kind == "empty" and m.narrations() == [] and m.calls() == []

    out = m.say("2-5")
    fast_only(m, out, m.turns["2-5"].expect.tools)

    out = m.say("2-6")
    assert out["replies"] == [m.turns["2-6"].chat["reply"]]
    m.runner.finish()
    task4 = m.task(4)
    assert task4.origin == "chat" and task4.state == "succeeded" and task4.kind == "empty" and m.narrations() == []
    replan = m.bodies("agent")[1]["messages"]
    assert replan[-1]["role"] == "tool" and "不能用 system_power_action" in replan[-1]["content"]  # PREFLIGHT 拒絕的原因交給重新規劃
    assert all("system_power_action" not in tool_names(b) for b in m.bodies("agent"))
    assert len(m.bodies("agent")) == 2 and m.calls() == []  # PREFLIGHT 拒絕 → 重新規劃 → EMPTY；睡眠、鎖定 0 次


def test_case_3_two_tasks_front_drift_merged_and_retry(main_env):
    m = main_env(3)
    out = m.say("3-1")
    assert out["replies"] == [m.turns["3-1"].chat["reply"]]
    out = m.say("3-2")
    assert out["replies"] == [m.turns["3-2"].chat["reply"]]
    task1, task2 = m.task(1), m.task(2)
    assert task2.extra["front_app"] == "Notes"

    m.runner.step()  # task_state(2, running)：兩件都排出步驟
    assert task1.state == task2.state == "running"
    out = m.say("3-3")
    fast_only(m, out, m.turns["3-3"].expect.tools)

    m.say("3-4")
    m.runner.run()  # 兩件在同一輪 step() 結束
    progress = m.narrations()
    m.say("3-5")
    m.runner.narrate()
    assert task1.kind == "succeeded" and task2.state == "failed"
    assert all(n != "front_action" for n, _ in m.run.calls)  # safety 否決：front_action 的 run_tool 0 次
    assert [n for n, _, _ in task1.calls] == ["web_answer", "web_search_or_open_url"] and task2.calls == []  # 明說開來看 → 開網頁照開
    plans1 = [b for b in m.cloud.bodies["agent"] if b["messages"][1]["content"].startswith(m.turns["3-1"].text)]
    assert len(plans1) == 2 and "web_answer" in json.dumps(plans1[1]["messages"][2:], ensure_ascii=False)  # 重新規劃恰好 1 次，帶著 web_answer 的結果
    assert sum(s == "progress" for s, _ in progress) <= 1 and m.narrations() == [("merged", (1, 2))]
    assert "reply" not in task1.extra  # web_answer 後面還開了網頁：結果走 Chat，不直接送查詢的回答

    out = m.say("3-6")
    assert out["replies"] == [m.turns["3-6"].chat["reply"]] and m.calls() == [m.turns["3-6"].expect.tools[0]]
    assert len(m.bodies("chat")) == 1 and m.task(3).origin == "chat"
    assert f"「{m.turns['3-2'].pre.slow}」那件事沒成" in m.chat_user()  # 看得到任務 #2 的失敗事實
    m.runner.finish()
    assert len(m.bodies("agent")) == 1 and m.task(3).kind == "empty" and m.narrations() == [] and m.calls() == [m.turns["3-6"].expect.tools[0]]

    out = m.say("3-7")
    assert out["replies"] == [m.turns["3-7"].chat["reply"]]
    m.runner.finish()
    assert m.task(4).kind == "succeeded" and m.narrations() == [("result", (4,))]
    user = m.bodies("agent")[0]["messages"][1]["content"]
    assert m.turns["3-2"].pre.slow in user and m.turns["3-6"].pre.slow in user and "本機已用過的工具" not in user
    chat_texts = [v for t in m.turns.values() for v in t.chat.values()]
    assert not any(text in user for text in chat_texts)
