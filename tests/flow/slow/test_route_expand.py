"""聊天室主動展開（result 事件的 expand）整條路由：看畫面 screen → 模型回覆 chat → 動作數／回覆字數 complex，其餘不帶欄位。
規格見 docs/plans/completed/2026-11-18-chat-window-expand.md §4.1"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.llm import llm_client
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.pipeline import expand_reason
from support.fakes.cloud_script import Script
from support.fakes.cloud import forbid_cloud, tc
from support.fakes.screen import Screen

BRIGHT = "螢幕太亮了眼睛好痛"  # Fast Path 未命中，會交給 Slow Path
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})


def expand(out):
    return out.get("expand")


# ---------- 單元：判斷順序與門檻 ----------
def ctx_with(calls=(), replies=(), ai_reply=False):
    ctx = ExecContext()
    ctx.calls, ctx.replies, ctx.ai_reply = list(calls), list(replies), ai_reply
    return ctx


def test_expand_reason_priority_and_thresholds():
    ok = lambda name: (name, {}, True)  # noqa: E731
    assert expand_reason(ctx_with()) is None
    assert expand_reason(ctx_with([("read_screen", {}, True)], ["a" * 99], ai_reply=True)) == "screen"
    assert expand_reason(ctx_with([("read_screen", {}, False)])) is None  # 看畫面失敗不算
    assert expand_reason(ctx_with([ok("a"), ok("b")], ai_reply=True)) == "chat"
    assert expand_reason(ctx_with([ok("a")])) is None
    assert expand_reason(ctx_with([ok("a"), ok("b")])) == "complex"
    assert expand_reason(ctx_with([("a", {}, False), ("b", {}, False)])) == "complex"  # 失敗、略過也算執行過的動作
    assert expand_reason(ctx_with([ok("a"), ok("chat_reply")])) is None  # chat_reply 是回覆不是動作
    assert config.EXPAND_REPLY_CHARS == 20 and config.EXPAND_MIN_ACTIONS == 2
    assert expand_reason(ctx_with(replies=["字" * 20])) is None  # 剛好 20 字不展開
    assert expand_reason(ctx_with(replies=["字" * 21])) == "complex"
    assert expand_reason(ctx_with(replies=["字" * 10, " " + "字" * 11 + " "])) == "complex"  # 多段回覆合計、去掉頭尾空白


# ---------- Fast Path ----------
def test_single_fast_action_does_not_expand(sh):
    out = r.process_voice_command("打開小算盤")
    assert expand(out) is None and "expand" not in out


def test_two_actions_in_one_sentence_expand_as_complex(sh):
    assert expand(r.process_voice_command("打開小算盤，音量調到 30")) == "complex"


def test_open_safari_then_search_is_complex(sh, monkeypatch):
    forbid_cloud(monkeypatch)
    assert expand(r.process_voice_command("開 Safari 然後搜尋天氣")) == "complex"


def test_many_local_matches_reply_is_long_enough_to_expand(find_env):
    t = 1_700_000_000
    find_env.mdfind_paths = [find_env.touch(f"macai_find_test/驗收報告{c}.pdf", mtime=t - i) for i, c in enumerate("ABC")]
    out = r.process_voice_command("找驗收報告")
    assert expand(out) == "complex" and out["steps"][0]["choices"]["total"] == 4  # 本機 3 筆＋Google 1 筆（聯合搜尋 U9）；清單仍在角色視窗，聊天室只是多一處看


# ---------- 看畫面 ----------
def test_read_screen_expands_as_screen(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path)
    assert expand(r.process_voice_command("截圖")) == "screen"


def test_failed_read_screen_does_not_expand(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, vl_reply=llm_client.LLMUnavailable("連不上"))
    out = r.process_voice_command("截圖")
    assert out["steps"][0]["status"] == "llm_unavailable" and expand(out) is None


# ---------- 沒有雲端 ----------
def test_no_cloud_error_is_not_a_chat_reply(sh):
    out = r.process_voice_command("講個笑話")
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("講個笑話")] and expand(out) == "complex"  # 固定句超過 20 字


# ---------- 雲端 ----------
def test_cloud_text_reply_expands_as_chat(cloud, sh, runner):
    cloud.reply = {"content": "好的～"}  # 前景 Chat 的回話被採用 → chat
    assert expand(r.process_voice_command("你好呀")) == "chat"


def test_cloud_action_with_adopted_text_expands_as_chat(cloud, sh, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["好"])  # DIM 在背景任務執行，不算進這一句的 ctx；前景的「好」被採用
    assert expand(r.process_voice_command(BRIGHT)) == "chat"
    runner.finish()
    assert [n for n, _, ok in runner.tasks[0].calls if ok] == ["adjust_screen_brightness"]


def test_claim_of_done_is_replaced_and_does_not_expand(cloud, sh, runner):
    cloud.reply = Script(agent=[[tc("not_a_tool")], [tc("not_a_tool")]], chat=["已經幫你調暗了"])  # 含完成宣稱 → 不採用；背景規劃兩次都被拒
    out = r.process_voice_command(BRIGHT)
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and expand(out) is None  # 12 字
    runner.finish()
    task = runner.tasks[0]
    assert task.state == "failed" and task.extra["fail_reason"] == "rejected" and task.calls == [] and sh == []


@pytest.mark.parametrize("text", ["看一下畫面上有什麼"])
def test_cloud_read_screen_expands_as_screen(cloud, monkeypatch, tmp_path, text):
    Screen(monkeypatch, tmp_path)
    cloud.reply = {"tool_calls": [tc("read_screen")]}
    assert expand(r.process_voice_command(text)) in ("screen",)
