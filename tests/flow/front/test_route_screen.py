"""看畫面整條路由（ADR 0042）：Fast Path 不接，前景 Chat 回一句、背景 Agent 呼叫 read_screen（截圖＋雲端看圖），看到的內容當成事實交給旁白的 Chat 轉述；
Agent 沒選 read_screen 時補上；頁面／網頁只截前景瀏覽器視窗；沒有雲端不截圖"""
import subprocess

import pytest

import mac_ai.router as r
from mac_ai.router.exec import exec_context
from mac_ai.router.llm.cloud_client import CLOUD_VISION_SYSTEM_PROMPT
from mac_ai.router.slow_path import NO_CLOUD_REPLY
from support.expect import fast_matches
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script
from support.fakes.screen import Screen

SEEN = "天氣：晴，氣溫 25 度"  # 雲端看圖的回覆
RELAY = "哼，外面是晴天啦"  # 旁白的 Chat 轉述


def look(cloud, runner, text, **kw):
    """Agent 規劃 read_screen → 任務跑完；回 (劇本, 送出的旁白, 任務)"""
    cloud.reply = script = Script(**{"agent": [[tc("read_screen")]], "chat": ["本座看看", RELAY], "answer": [SEEN], **kw})
    out = r.process_voice_command(text)
    assert [st["kind"] for st in out["steps"]] == ["slow"] and out["replies"] == ["本座看看"], text
    texts = runner.finish()
    (task,) = runner.tasks
    return script, texts, task


# ---------- 看畫面、截圖：Fast Path 0 命中，交給 Agent（F13～F15）----------
SCREEN_PHRASES = [
    "看一下畫面寫什麼", "幫我截圖看這張圖片在說什麼", "那你截這張圖看一下", "截圖", "截個圖", "截個圖看看", "截一下圖", "螢幕截圖", "幫我截圖",
    "截圖並說明", "截圖看這個畫面", "看一下這張圖片", "看這張圖片在說什麼", "這張圖片在說什麼", "這張圖在寫什麼", "這張圖片是什麼", "分析這張圖",
    "幫我看看畫面上寫什麼", "幫我看一下螢幕上有什麼", "螢幕上寫什麼", "幫我瞄一下螢幕", "screen 上寫了什麼",
]
PAGE_PHRASES = [
    "幫我看看這個網頁在寫什麼", "看看這個頁面在說什麼", "讀一下網頁上有什麼", "瞄一下網頁在寫啥",
    "辨識這個頁面", "這頁在寫什麼", "幫我看一下這個網頁",
]


@pytest.mark.parametrize("text", SCREEN_PHRASES + PAGE_PHRASES)
def test_screen_phrases_are_not_taken_by_the_fast_path(text):
    assert all(m is None for m in fast_matches(text)), text


@pytest.mark.parametrize("text", SCREEN_PHRASES)
def test_screen_is_read_by_the_agent_and_relayed_by_chat(cloud, monkeypatch, tmp_path, runner, text):
    s = Screen(monkeypatch, tmp_path)
    script, texts, task = look(cloud, runner, text)
    assert s.names == ["screencapture", "sips", "sips"]  # 截圖、縮圖、轉 JPEG；沒有開網頁，不等待
    (vision,) = script.bodies["answer"]
    assert "tools" not in vision and vision["messages"][0]["content"] == CLOUD_VISION_SYSTEM_PROMPT
    assert [n for n, _, ok in task.calls if ok] == ["read_screen"] and task.extra["reply"] == SEEN
    assert SEEN in script.bodies["chat"][1]["messages"][1]["content"] and texts == [RELAY]  # 看到的內容是事實，送出的是轉述


@pytest.mark.parametrize("relay", [OSError("down"), "已經幫你打開了"])  # Chat 失敗、聲稱動手做了事
def test_failed_relay_sends_what_was_seen(cloud, monkeypatch, tmp_path, runner, relay):
    Screen(monkeypatch, tmp_path)
    _, texts, _ = look(cloud, runner, "看一下畫面寫什麼", chat=["本座看看", relay])
    assert texts == [SEEN]


@pytest.mark.parametrize("text", ["看一下畫面寫什麼", "截圖", "這個網頁在說什麼"])
def test_without_cloud_nothing_is_captured(monkeypatch, tmp_path, runner, text):
    s = Screen(monkeypatch, tmp_path)
    out = r.process_voice_command(text)
    assert out["replies"] == [NO_CLOUD_REPLY.format(text)] and runner.tasks == [] and s.calls == []
    assert r.read_screen() == "❌ 沒有雲端 AI，看不了畫面" and s.calls == []


@pytest.mark.parametrize("text", [
    "不要截圖", "剛剛截圖了", "我昨天截圖", "怎麼截圖", "對這張圖片", "截圖在哪裡", "這張圖片",
])
def test_screenshot_negative_or_incomplete_phrases_do_not_capture(cloud, monkeypatch, tmp_path, runner, text):
    assert all(m is None for m in fast_matches(text)), text
    s = Screen(monkeypatch, tmp_path)
    r.process_voice_command(text)
    runner.finish()
    assert s.names == []


@pytest.mark.parametrize("text", [
    "看看台北天氣", "看看天氣怎麼樣", "幫我看看有什麼好吃的拉麵", "畫面上的字太小怎麼辦", "螢幕是什麼",
    "不要看畫面上寫什麼", "昨天畫面上寫什麼", "沒有我說的是這網頁", "看看網頁是什麼",
])
def test_look_question_guards_still_block_fast_read_screen(text):
    ms = fast_matches(text)
    assert not any(m is not None and ("read_screen", {}) in m.actions for m in ms), text


# ---------- Agent 沒選 read_screen 的『看畫面』請求：補上，不讓 Chat 編內容 ----------
@pytest.mark.parametrize("text", ["看一下現在畫面的內容是什麼", "麻煩念一下螢幕上的字"])
def test_look_request_missed_by_the_agent_still_reads_the_screen(cloud, monkeypatch, tmp_path, runner, text):
    assert all(m is None for m in fast_matches(text)), "這句不該被 Fast Path 接走，否則測不到補救"
    s = Screen(monkeypatch, tmp_path)
    cloud.reply = Script(answer=["天氣：晴"])
    assert r.process_voice_command(text)["steps"][0]["kind"] == "slow"
    runner.finish()
    (task,) = runner.tasks
    assert s.names == ["screencapture", "sips", "sips"] and [n for n, _, _ in task.calls] == ["read_screen"]


@pytest.mark.parametrize("text", ["網頁是什麼", "螢幕解析度是什麼", "怎麼看螢幕亮度", "能看到畫面嗎", "不要看畫面上寫什麼", "昨天看過畫面"])
def test_non_look_requests_are_not_read_from_the_screen(cloud, monkeypatch, tmp_path, runner, text):
    """不是要看畫面（含否定、敘述）：Agent 空計畫時不補 read_screen"""
    s = Screen(monkeypatch, tmp_path)
    r.process_voice_command(text)
    assert runner.finish() == [] and s.names == [] and runner.tasks[0].kind == "empty"


# ---------- 說「頁面／網頁」只截前景瀏覽器視窗 ----------
WIN = "16304\tSafari\t今天台灣股票股市 - Google 搜尋"
JXA = ["osascript", "-l", "JavaScript"]


def _shots(s):
    return [c for c in s.calls if c[0] == "screencapture"]


def read(cloud, utterance, **ctx):
    """直接執行 read_screen（任務執行時的樣子）；回 (結果, ctx)"""
    cloud.reply = Script(answer=[SEEN])
    ctx = exec_context.ExecContext(utterance=utterance, step={}, **ctx)
    return r.read_screen(ctx), ctx


@pytest.mark.parametrize("text", PAGE_PHRASES)
def test_page_words_capture_only_the_front_browser_window(cloud, monkeypatch, tmp_path, runner, text):
    s = Screen(monkeypatch, tmp_path, window_out=WIN)
    _, texts, task = look(cloud, runner, text)
    assert s.names == ["osascript", "screencapture", "sips", "sips"]
    assert s.calls[0][:3] == JXA and "Safari" in s.calls[0][4] and "Google Chrome" in s.calls[0][4]
    assert _shots(s)[0][:5] == ["screencapture", "-x", "-o", "-l", "16304"]  # 指定視窗，不是整個螢幕
    ctx = task.extra["ctx"]
    assert ctx.results == [f"✅ 畫面內容（Safari視窗「今天台灣股票股市 - Google 搜尋」）：{SEEN}"]
    assert ctx.step["capture_target"] == "Safari視窗「今天台灣股票股市 - Google 搜尋」"
    assert task.extra["reply"] == SEEN and texts == [RELAY]  # 給使用者的回覆不含截圖來源


@pytest.mark.parametrize("text", ["螢幕上有什麼", "幫我截圖看這張圖片在說什麼", "截圖", "辨識目前的畫面"])
def test_screen_words_still_capture_whole_screen_without_window_lookup(cloud, monkeypatch, tmp_path, text):
    s = Screen(monkeypatch, tmp_path, window_out=WIN)  # 就算有瀏覽器視窗也不查、不用
    result, _ = read(cloud, text)
    assert s.names == ["screencapture", "sips", "sips"]
    assert _shots(s)[0][:3] == ["screencapture", "-x", "-m"] and result == f"✅ 畫面內容（整個螢幕）：{SEEN}"


@pytest.mark.parametrize("window_out", ["", "Safari", "abc\tSafari\t標題", "\t", "missing value"])  # 沒有瀏覽器視窗、輸出畸形
def test_page_without_browser_window_falls_back_to_whole_screen(cloud, monkeypatch, tmp_path, window_out):
    s = Screen(monkeypatch, tmp_path, window_out=window_out)
    result, _ = read(cloud, "辨識這個頁面")
    assert s.names == ["osascript", "screencapture", "sips", "sips"] and _shots(s)[0][:3] == ["screencapture", "-x", "-m"]
    assert result.startswith("✅ 畫面內容（整個螢幕）：")


def test_window_without_title_is_labelled_by_browser_only(cloud, monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, window_out="7029\tGoogle Chrome")
    assert read(cloud, "辨識這個頁面")[0].startswith("✅ 畫面內容（Google Chrome視窗）：")


def test_window_capture_failure_falls_back_to_whole_screen(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path, window_out=WIN)
    real_run = s.run

    def run(cmd, **kw):
        if cmd[0] == "screencapture" and "-l" in cmd:  # 視窗截不到（例如剛好被最小化）
            s.calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "could not create image from window")
        return real_run(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    result, _ = read(cloud, "辨識這個頁面")
    assert [c[:4] for c in _shots(s)] == [["screencapture", "-x", "-o", "-l"], ["screencapture", "-x", "-m", _shots(s)[1][3]]]
    assert result.startswith("✅ 畫面內容（整個螢幕）：")


def test_window_lookup_is_limited_to_the_browser_this_task_opened(cloud, monkeypatch, tmp_path):
    """任務自己先開了 Chrome 再看：只找 Chrome，不會截到另一個瀏覽器的視窗"""
    s = Screen(monkeypatch, tmp_path, window_out="7029\tGoogle Chrome\t新分頁")
    read(cloud, "辨識這個頁面", last_browser="Google Chrome")
    script = next(c for c in s.calls if c[:3] == JXA)[4]
    assert 'const owners = ["Google Chrome"];' in script
    assert _shots(s)[0][:5] == ["screencapture", "-x", "-o", "-l", "7029"]


def test_website_word_also_means_page_scope(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path, window_out=WIN)
    assert read(cloud, "看一下這個網站")[0].startswith("✅ 畫面內容（Safari視窗")
    assert _shots(s)[0][:5] == ["screencapture", "-x", "-o", "-l", "16304"]


def test_read_screen_without_context_captures_whole_screen(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path, window_out=WIN)
    cloud.reply = Script(answer=[SEEN])
    assert r.read_screen() == f"✅ 畫面內容（整個螢幕）：{SEEN}"
    assert s.names == ["screencapture", "sips", "sips"]
