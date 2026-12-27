"""Windows 的瀏覽器與音樂：開網址、讀網址列、分頁、播放控制、點歌、回饋（假的 GSMTC、鍵盤與桌面，兩個平台都能跑）"""
import contextlib
import sys
import types

import pytest

from mac_ai.router.exec.browser_tools import browser_tab
from mac_ai.router.osapi import front as os_front
from mac_ai.router.pipeline import process_voice_command
from mac_ai.router.state import music_prefs
from mac_ai.router.text import context, lexicon
from mac_ai.router.windows import apps, front, media, uia
from support.fakes.youtube import net, set_real  # noqa: F401  fixture
from support.music import T0, Y_ID, Y_QUERY, Y_URL, _events, mclock  # noqa: F401  fixture

CHROME, EDGE = "Google Chrome", "Microsoft Edge"
PLAYING, PAUSED, CHANGING, STOPPED = 4, 5, 2, 3
MV_TITLE = "周杰倫 Jay Chou【晴天 Sunny Day】Official MV"  # YouTube 播放器回報的影片標題


class Op:
    """假的 WinRT 非同步操作；status=0 是逾時"""

    def __init__(self, result, status=1):
        self.result, self.status, self.cancelled = result, status, False

    def wait(self, seconds):
        assert 0 < seconds <= 5
        return self.status

    def cancel(self):
        self.cancelled = True

    def get_results(self):
        return self.result


class Session:
    def __init__(self, source, status, title="", artist="", obey=True, accept=True, skip=True):
        self.source_app_user_model_id, self.status, self.title, self.artist = source, status, title, artist
        self.obey, self.accept, self.log, self.slow = obey, accept, [], False
        self.controls = types.SimpleNamespace(is_next_enabled=skip, is_previous_enabled=skip, is_pause_enabled=True, is_play_enabled=True)

    def get_playback_info(self):
        return types.SimpleNamespace(playback_status=self.status, controls=self.controls)

    def _do(self, name, status=None):
        self.log.append(name)
        if self.slow:
            return Op(None, 0)
        if self.obey and self.accept and status is not None:
            self.status = status
        return Op(self.accept)

    def try_pause_async(self):
        return self._do("pause", PAUSED)

    def try_play_async(self):
        return self._do("play", PLAYING)

    def try_skip_next_async(self):
        return self._do("next")

    def try_skip_previous_async(self):
        return self._do("prev")

    def try_get_media_properties_async(self):
        return Op(types.SimpleNamespace(title=self.title, artist=self.artist))


class Desk:
    """假的 Windows：sessions＝播放來源；wins＝由前到後的瀏覽器視窗；opened＝開出去的 (目標, 參數)；keys＝送出的按鍵"""

    def __init__(self, monkeypatch):
        self.sessions, self.wins, self.opened, self.keys, self.now, self.on_open = [], [CHROME], [], [], None, None
        manager = types.SimpleNamespace(request_async=lambda: Op(types.SimpleNamespace(get_sessions=lambda: list(self.sessions))))
        for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.control"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        sys.modules["winrt.windows.media.control"].GlobalSystemMediaTransportControlsSessionManager = manager
        exe = {CHROME: r"C:\g\chrome.exe", EDGE: r"C:\m\msedge.exe", "LINE": r"C:\l\LINE.exe"}
        monkeypatch.setattr(front, "com", lambda sta=False: contextlib.nullcontext())
        monkeypatch.setattr(front, "windows", lambda: [front.Window(i, i, exe[n], "c", "t") for i, n in enumerate(self.wins, 1)])
        monkeypatch.setattr(front, "read_front", lambda: self.now)
        monkeypatch.setattr(os_front, "read_front", lambda: self.now)
        monkeypatch.setattr(apps, "_items", {n: apps.StartItem(n, n, exe[n]) for n in (CHROME, EDGE)})
        monkeypatch.setitem(front._EXE_TO_APP, "msedge.exe", EDGE)  # macOS 載入的詞庫沒有 Edge
        monkeypatch.setattr(apps, "launch", self._launch)
        monkeypatch.setattr(uia, "_elevated", lambda pid: False)
        monkeypatch.setattr(uia, "_press", self._press)
        monkeypatch.setattr(uia, "_BROWSER_WAIT_S", 0.0)
        monkeypatch.setattr(media, "_opened_at", None)
        monkeypatch.setattr(media, "_LOAD_WAIT_S", 0.0)
        monkeypatch.setattr(media, "_CONFIRM_WAIT_S", 0.0)

    def _launch(self, target, args=None):
        self.opened.append((target, args))
        if self.on_open is not None:
            self.on_open()
        return True, ""

    def _press(self, f, binding, still):
        assert uia._codes(binding["keys"])
        if not still():
            return "front_changed"
        self.keys.append("+".join(binding["keys"]))
        return "ok"

    def focus(self, app, window=70):
        self.now = None if app is None else context.FrontContext(app, lexicon.APP_KIND.get(app, "other"), 7, window)

    def actions(self):
        return [s.log for s in self.sessions]


@pytest.fixture
def desk(monkeypatch, windows):
    return Desk(monkeypatch)


def say(text):
    steps = process_voice_command(text)["steps"]
    return steps[-1]["logs"][0]


# ---------- 開網址 ----------
def test_open_url_cannot_smuggle_browser_arguments(desk):
    assert apps.open_url('https://x.test/a" --load-extension="C:\\e', CHROME)[0]
    target, args = desk.opened[0]
    assert target.endswith("chrome.exe") and args.count('"') == 2 and " " not in args and "\\" not in args
    assert apps.open_url("https://x.test/天氣?q=1") == (True, "") and desk.opened[1] == ("https://x.test/天氣?q=1", None)


@pytest.mark.parametrize("url", ["file:///C:/x.exe", "C:\\x.exe", "javascript:alert(1)", "ms-settings:", "", "HTTPS//x"])
def test_open_url_only_takes_web_addresses(desk, url):
    assert not apps.open_url(url, CHROME)[0] and not apps.open_url(url)[0] and desk.opened == []


def test_browser_that_is_open_but_not_in_the_start_menu_is_usable(desk, monkeypatch):
    monkeypatch.setattr(apps, "_items", {"X": apps.StartItem("X", "x", "")})
    assert apps.open_url("https://x.test", CHROME)[0] and desk.opened[0][0].endswith("chrome.exe")
    assert apps.open_url("https://x.test", EDGE) == (False, "這台電腦沒有安裝")


# ---------- B10：讀網址列與站內搜尋 ----------
@pytest.mark.parametrize("text, host", [
    ("youtube.com/watch?v=abc", "youtube.com"), ("https://www.youtube.com/", "www.youtube.com"), ("github.com/a?u=http://b.c", "github.com"),
    ("晴天 周杰倫", ""), ("", ""), ("chrome://settings", ""), ("localhost:3000/a", "localhost"),
])
def test_read_host_completes_the_hidden_scheme(desk, monkeypatch, text, host):
    monkeypatch.setattr(front, "foreground", lambda: front.Window(5, 5, r"C:\g\chrome.exe", "c", "t"))
    monkeypatch.setattr(front, "_address", lambda hwnd: text)
    assert front.read_host(CHROME) == host
    assert front.read_host(EDGE) == "" and front.read_host("Safari") == ""  # 前景不是它


@pytest.mark.parametrize("focused, value, want", [(False, "youtube.com", "youtube.com"), (True, "youtube.com", ""), (False, None, "")])
def test_address_bar_is_ignored_while_typing(monkeypatch, focused, value, want):
    bar = types.SimpleNamespace(GetCurrentPropertyValue={30008: focused, 30045: value}.get)
    root = types.SimpleNamespace(ElementFromHandle=lambda h: types.SimpleNamespace(FindFirst=lambda scope, cond: bar if (scope, cond) == (4, (30012, "OmniboxViewViews")) else None),
                                 CreatePropertyCondition=lambda prop, v: (prop, v))
    client = types.ModuleType("comtypes.client")
    client.GetModule = lambda name: types.SimpleNamespace(CUIAutomation8=1, IUIAutomation2=2)
    client.CreateObject = lambda cls, interface: root
    monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
    monkeypatch.setitem(sys.modules, "comtypes.client", client)
    assert front._address(1) == want
    assert 0 < root.ConnectionTimeout <= 2000 and 0 < root.TransactionTimeout <= 5000


@pytest.mark.parametrize("app, exe", [(CHROME, "chrome.exe"), (EDGE, "msedge.exe")])
def test_b10_search_inside_the_front_site(desk, monkeypatch, app, exe):
    desk.focus(app)
    monkeypatch.setattr(os_front, "read_host", lambda name: "www.youtube.com")
    assert say("搜尋貓咪") == "✅ 已在 YouTube 搜尋：貓咪"
    assert desk.opened == [(desk.opened[0][0], '"https://www.youtube.com/results?search_query=%E8%B2%93%E5%92%AA"')] and desk.opened[0][0].endswith(exe)


def test_search_without_a_known_site_uses_google(desk):
    desk.focus("LINE")
    assert say("上網搜尋貓咪").startswith("✅") and desk.opened == [("https://www.google.com/search?q=%E8%B2%93%E5%92%AA", None)]


# ---------- 分頁 ----------
@pytest.mark.parametrize("app", [CHROME, EDGE])
@pytest.mark.parametrize("text, keys", [("開新分頁", "ctrl+T"), ("關閉分頁", "ctrl+W"), ("重新整理", "ctrl+R"), ("下一個分頁", "ctrl+tab"), ("上一個分頁", "ctrl+shift+tab")])
def test_tabs_of_the_front_browser(desk, app, text, keys):
    desk.focus(app)
    assert say(text).startswith(f"✅ {app}：") and desk.keys == [keys]


@pytest.mark.parametrize("app", ["LINE", None, "Firefox"])
def test_tabs_need_the_browser_in_front(desk, app):
    desk.focus(app)
    assert say("關閉分頁").startswith("⚠️") and desk.keys == []


def test_just_opened_browser_must_be_the_one_in_front(desk):
    desk.focus(CHROME)
    assert browser_tab("new", EDGE).startswith("⚠️ 最前面的不是Microsoft Edge") and desk.keys == []
    desk.focus(EDGE)
    assert browser_tab("new", EDGE).startswith("✅")


def test_tab_is_not_touched_when_the_window_changes(desk, monkeypatch):
    desk.focus(CHROME)
    first, later = desk.now, context.FrontContext(CHROME, "browser", 7, 71)
    reads = iter([first])
    monkeypatch.setattr(front, "read_front", lambda: next(reads, later))
    assert browser_tab("close").startswith("❌ 最前面的") and desk.keys == []


# ---------- B7 媒體 3 項、B9 ----------
@pytest.mark.parametrize("source, app", [("chrome.exe", CHROME), ("Chrome", CHROME), ("MSEdge", EDGE), ("msedge.exe", EDGE), ("Spotify.exe", "Spotify")])
def test_source_names(desk, source, app):
    assert media._app_of(source) == app


@pytest.mark.parametrize("source", ["chrome.exe", "MSEdge"])
def test_b7_media_shortcuts_three_times(desk, source):
    desk.focus("LINE")
    for _ in range(3):
        s = Session(source, PLAYING)
        desk.sessions = [s]
        assert say("暫停").startswith("✅") and say("繼續").startswith("✅") and say("下一首").startswith("✅") and say("上一首").startswith("✅")
        assert s.log == ["pause", "play", "next", "prev"] and s.status == PLAYING


def test_b9_second_pause_does_not_start_playing(desk):
    s = Session("chrome.exe", PLAYING)
    desk.sessions = [s]
    assert say("暫停") == "✅ 暫停（系統播放控制）" and say("暫停").startswith("✅ 暫停：已經是這個狀態")
    assert s.log == ["pause"] and s.status == PAUSED


def test_play_word_sends_the_opposite_of_the_current_state(desk):
    s = Session("chrome.exe", PAUSED)
    desk.sessions = [s]
    say("播放")
    say("播放")
    assert s.log == ["play", "pause"]


def test_resume_never_starts_a_second_source(desk):
    desk.sessions = [Session("chrome.exe", PAUSED), Session("Spotify.exe", PLAYING)]
    desk.focus(CHROME)
    assert "已經是這個狀態" in say("繼續") and desk.actions() == [[], []]


@pytest.mark.parametrize("status, text", [(PLAYING, "暫停"), (PLAYING, "下一首"), (PAUSED, "繼續"), (PAUSED, "播放")])
def test_b9_several_sources_need_the_front_app_to_decide(desk, status, text):
    desk.sessions = [Session("chrome.exe", status), Session("Spotify.exe", status)]
    desk.focus("LINE")
    assert say(text).startswith("⚠️ 不只一個") and desk.actions() == [[], []]
    desk.focus(CHROME)
    assert say(text).startswith("✅") and len(desk.sessions[0].log) == 1 and desk.sessions[1].log == []


def test_same_browser_with_two_sources_is_ambiguous(desk):
    desk.sessions = [Session("chrome.exe", PLAYING), Session("Chrome", PLAYING)]
    desk.focus(CHROME)
    assert say("暫停").startswith("⚠️ 不只一個") and desk.actions() == [[], []]


@pytest.mark.parametrize("sessions", [[], [Session("chrome.exe", STOPPED)]])
def test_b9_no_source(desk, sessions):
    desk.sessions = sessions
    assert say("暫停").startswith("⚠️ 找不到") and say("下一首").startswith("⚠️ 找不到")


def test_b9_loading_source_is_not_controlled(desk):
    desk.sessions = [Session("chrome.exe", CHANGING)]
    assert say("暫停").startswith("⚠️ 音樂還在載入") and desk.actions() == [[]]


@pytest.mark.parametrize("make, want", [
    (dict(obey=False), "❌"), (dict(accept=False), "❌"),
])
def test_unconfirmed_pause_is_not_reported_as_done(desk, make, want):
    desk.sessions = [Session("chrome.exe", PLAYING, **make)]
    assert say("暫停").startswith(want)


def test_unanswered_call_is_cancelled_and_reported(desk):
    s = Session("chrome.exe", PLAYING)
    s.slow = True
    desk.sessions = [s]
    assert say("暫停").startswith("❌")


def test_unsupported_skip_is_reported(desk):
    desk.sessions = [Session("chrome.exe", PLAYING, skip=False)]
    assert say("下一首").startswith("⚠️ 目前播放的內容不支援「下一首」") and desk.actions() == [[]]


def test_skipping_another_player_does_not_count_against_the_last_song(desk, music_db, mclock):
    desk.sessions = [Session("Spotify.exe", PLAYING)]
    say("下一首")
    assert desk.actions() == [["next"]] and _events(music_db) == []
    desk.sessions = [Session("chrome.exe", PLAYING)]
    say("下一首")
    assert [e[0] for e in _events(music_db)] == ["next"]


# ---------- B9：點歌 ----------
@pytest.mark.parametrize("browser, exe", [(CHROME, "chrome.exe"), (EDGE, "msedge.exe")])
def test_b9_play_pauses_every_source_before_opening(desk, net, music_db, mclock, browser, exe):
    set_real(net, "qingtian")
    desk.wins = ["LINE", browser, CHROME]
    desk.sessions = [Session("chrome.exe", PLAYING), Session("Spotify.exe", PLAYING)]
    seen = []
    desk.on_open = lambda: seen.append([s.status for s in desk.sessions])
    assert say("我想聽晴天").startswith("✅ 播放：")
    assert seen == [[PAUSED, PAUSED]] and desk.opened[0][0].endswith(exe) and desk.opened[0][1] == f'"{Y_URL}"'
    assert [e[4] for e in _events(music_db, "play")] == [Y_ID]


def test_play_without_any_browser_window_uses_the_default_browser(desk, net):
    set_real(net, "qingtian")
    desk.wins = ["LINE"]
    assert say("我想聽晴天").startswith("✅") and desk.opened == [(Y_URL, None)]


@pytest.mark.parametrize("bad", ["obey", "slow"])
def test_b9_nothing_opens_when_the_old_music_does_not_stop(desk, net, music_db, mclock, bad):
    set_real(net, "qingtian")
    s = Session("chrome.exe", PLAYING, obey=bad != "obey")
    s.slow = bad == "slow"
    desk.sessions = [s]
    assert say("我想聽晴天").startswith("❌") and desk.opened == []
    assert [e[7] for e in _events(music_db, "play")] == [0]  # 記成失敗，不學


def test_b9_two_songs_in_a_row_never_overlap(desk, net):
    set_real(net, "qingtian")
    assert say("我想聽晴天").startswith("✅")
    assert say("我想聽晴天").startswith("❌") and len(desk.opened) == 1  # 第一首還沒開始播：先不開第二首
    assert say("暫停").startswith("⚠️ 音樂還在載入")
    desk.sessions = [Session("chrome.exe", PLAYING)]
    assert say("我想聽晴天").startswith("✅") and desk.actions() == [["pause"]] and len(desk.opened) == 2


def test_page_that_never_plays_stops_blocking_after_a_while(desk, net, monkeypatch):
    set_real(net, "qingtian")
    say("我想聽晴天")
    monkeypatch.setattr(media, "_opened_at", media._opened_at - media._LOADING_S)
    assert say("我想聽晴天").startswith("✅") and len(desk.opened) == 2


def test_replace_opens_the_next_candidate_in_a_new_tab(desk, net, music_db, mclock):
    set_real(net, "qingtian")
    say("我想聽晴天")
    desk.sessions = [Session("chrome.exe", PLAYING)]
    assert say("換一首").startswith("✅ 換一首（第 2") and desk.actions() == [["pause"]]
    assert len(desk.opened) == 2 and Y_ID not in desk.opened[1][1]


# ---------- B9：回饋只記在確定的那一首 ----------
@pytest.fixture
def played(desk, net, music_db, mclock):
    set_real(net, "qingtian")
    say("我想聽晴天")
    return music_db


def _feedback(music_db):
    return [(e[0], e[4]) for e in _events(music_db) if e[0] in ("like", "dislike")]


@pytest.mark.parametrize("text, kind", [("我喜歡這首", "like"), ("不要再放這首", "dislike")])
def test_feedback_on_the_song_that_is_playing(desk, played, text, kind):
    desk.sessions = [Session("chrome.exe", PLAYING, MV_TITLE, "周杰倫 Jay Chou")]
    assert say(text).startswith("✅ 記下了") and _feedback(played) == [(kind, Y_ID)]


@pytest.mark.parametrize("title, artist", [
    ("周杰倫 Jay Chou【稻香 Rice Field】Official MV", "周杰倫 Jay Chou"),  # 手動換歌、合輯播到下一首
    ("晴天 - 某人翻唱", "某人"), ("周杰倫 晴天 演唱會現場", "周杰倫 Jay Chou"), ("周杰倫 晴天 (Live)", "周杰倫 Jay Chou"),
    ("晴天 cover 周杰倫", "路人"), ("晴天", "路人"), ("周杰倫 晴天 七里香 稻香 連續播放", "音樂合輯"), ("", ""),
])
def test_feedback_is_not_written_for_another_song(desk, played, title, artist):
    desk.sessions = [Session("chrome.exe", PLAYING, title, artist)]
    assert say("我喜歡這首").startswith("⚠️") and _feedback(played) == []


def test_feedback_needs_one_browser_source(desk, played):
    desk.sessions = [Session("Spotify.exe", PLAYING, MV_TITLE, "周杰倫")]
    assert say("我喜歡這首").startswith("⚠️")
    desk.sessions = [Session("chrome.exe", PLAYING, MV_TITLE, "周杰倫"), Session("MSEdge", PLAYING, "x", "y")]
    assert say("我喜歡這首").startswith("⚠️") and _feedback(played) == []


def test_two_recorded_videos_with_the_same_name_are_ambiguous(played):
    c = played.conn()
    assert music_prefs.match_video(c, MV_TITLE, "周杰倫 Jay Chou") == Y_ID
    music_prefs.upsert_video(c, "abcdefghijk", "晴天", "周杰倫", None, T0)
    assert music_prefs.match_video(c, MV_TITLE, "周杰倫 Jay Chou") is None
    assert Y_QUERY == "晴天"
