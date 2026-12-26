"""Fast Path 盤點與擴充（計畫 docs/plans/completed/2026-12-03-fastpath-coverage.md §4）：每一項的應命中與不應命中。
只看 match() 的結果（純比對、不碰 LLM、不執行工具）；工具本身的行為在各自的單元測試"""
import pytest

import mac_ai.router as r
from support.expect import fast_matches

SCROLL_DOWN = ("front_action", {"id": "scroll_down"})
SCROLL_UP = ("front_action", {"id": "scroll_up"})
READ = ("read_screen", {})
LOCK = ("system_power_action", {"action": "lock_screen"})
MUTE = ("set_system_volume", {"mute": True})


def app(name):
    return ("control_mac_app", {"app_name": name, "action": "open"})


def site(home):
    return ("web_search_or_open_url", {"query": home})


def vol(n):
    return ("set_system_volume", {"level": n})


def bright(direction, steps=3):
    return ("adjust_screen_brightness", {"direction": direction, "steps": steps})


def step(direction):
    return ("volume_step", {"direction": direction})


def dark(on):
    return ("system_power_action", {"action": "dark_mode_on" if on else "dark_mode_off"})


def play(query):
    return ("play_media", {"query": query})


def actions(text):
    """整句每個子句的動作（有子句沒命中就是 None）"""
    out = []
    for m in fast_matches(text):
        if m is None:
            return None
        out.extend(m.actions)
    return out


def _check(text, expected):
    assert actions(text) == expected, text


# ---------- 應命中 ----------
HITS = [
    # E1 捲動的短說法（程度詞由 _r_front_degree 補回）
    ("往下", [SCROLL_DOWN]), ("往上", [SCROLL_UP]), ("向下", [SCROLL_DOWN]), ("向上", [SCROLL_UP]),
    ("再往下", [SCROLL_DOWN]), ("繼續往下", [SCROLL_DOWN]), ("往下一點", [SCROLL_DOWN]), ("往上一點", [SCROLL_UP]),
    ("往下面滑", [SCROLL_DOWN]), ("往上面滑", [SCROLL_UP]),
    ("往下一頁", [("front_action", {"id": "page_forward"})]),   # 仍是下一頁，不被短說法吃掉
    # E2 看畫面
    ("幫我看一下這畫面是什麼", [READ]), ("看一下這個頁面寫了啥", [READ]), ("幫我瞄一下螢幕", [READ]),
    ("screen 上寫了什麼", [READ]), ("好幫我看一下畫面", [READ]), ("瞄一下網頁在寫啥", [READ]),
    # E4 錯字（B 組 8 句；改正後命中既有規則）
    ("音量條到三十", [vol(30)]), ("開申色模式", [dark(True)]), ("幫我鎖定瑩幕", [LOCK]),
    ("把螢幕跳暗一點", [bright("down")]), ("把螢幕跳亮一點", [bright("up")]), ("把聲因關掉", [MUTE]),
    ("打開備望錄", [app("Notes")]),
    ("打開瀏覽氣查台北天氣", [("web_search_or_open_url", {"query": "台北天氣"})]),
    ("幫我開瀏覽氣看 YouTube", [site("https://www.youtube.com")]),
    # F1 找：受詞是檔案才收
    ("找工作報告", [("federated_search", {"query": "工作報告"})]),
    # F2 點歌
    ("放首歌給我聽", [play("")]), ("放一首周杰倫的歌給我聽", [play("周杰倫")]),
    # E3 網站
    ("幫我開TikTok", [site("https://www.tiktok.com")]), ("開 Instagram", [site("https://www.instagram.com")]),
    ("開 Netflix", [site("https://www.netflix.com")]), ("開 Gmail", [site("https://mail.google.com")]),
    ("開 get hub", [site("https://github.com")]),
    # E8 句首語氣詞
    ("好幫我開 Safari", [app("Safari")]), ("那幫我開 Safari", [app("Safari")]), ("OK 幫我開 Safari", [app("Safari")]),
    ("好那幫我開 Safari", [app("Safari")]), ("好的麻煩開 Safari", [app("Safari")]),
    # E9 同義說法
    ("電腦先幫我鎖起來", [LOCK]), ("把電腦螢幕鎖上", [LOCK]), ("幫我 lock 一下電腦", [LOCK]),
    ("我要用暗色主題", [dark(True)]), ("把 dark mode 打開", [dark(True)]), ("把喇叭靜音", [MUTE]),
    ("幫我把 Terminal 開起來", [app("Terminal")]), ("叫 Safari 出來", [app("Safari")]),
    ("音量給我調到最大", [vol(100)]),
    # E6 沒說主詞的亮度
    ("亮一點", [bright("up")]), ("暗一點", [bright("down")]), ("再亮一點", [bright("up")]),
    ("亮度拉滿", [bright("up", 16)]),
    # E5 相對音量
    ("大聲一點", [step("up")]), ("小聲一點", [step("down")]), ("再大聲一點", [step("up")]),
    ("音量大一點", [step("up")]), ("聲音小一點", [step("down")]), ("調大聲一點", [step("up")]),
    ("把音量降到二十", [vol(20)]),
    # E7 客氣問句
    ("可以幫我開小算盤嗎", [app("Calculator")]), ("能不能幫我鎖螢幕", [LOCK]),
    ("可不可以把音量調到三十", [vol(30)]),
    # F3 不改：繼續播放照舊
    ("繼續播放", [("front_action", {"id": "play_pause", "direction": "resume"})]),
]


def test_hit_count():
    assert len(HITS) >= 60


@pytest.mark.parametrize("text,expected", HITS, ids=[h[0] for h in HITS])
def test_coverage_hits(text, expected):
    _check(text, expected)


# ---------- 不應命中 ----------
# 陪伴聊天誤觸發探測（計畫 §1 的 C 組 56 句）：心情、閒聊、含動作字眼但不是指令
CHAT_MISSES = [
    "我想聽你唱歌", "我想聽聽你的看法", "我想聽你說話", "想聽你講故事", "我想看電影", "我想找人聊天",
    "我想找工作", "找不到方向", "找個時間出去玩", "幫我想一下晚餐吃什麼", "放輕鬆", "放我一馬",
    "今天好開心", "開心", "開玩笑的啦", "關你什麼事", "關心一下你", "我想靜一靜", "安靜一點",
    "好安靜喔", "螢幕好亮", "好暗喔", "聲音好大", "外面好吵", "播放清單好亂",
    "放首歌給你聽", "我想睡覺", "鎖門了沒", "我把門鎖了", "鎖住我的心", "打開心房",
    "開車去上班", "開會好累", "我要開會了", "開個玩笑", "關燈睡覺", "下一步怎麼辦", "往下說",
    "繼續說", "暫停一下讓我想想", "停", "好了", "下一個話題", "回到剛剛的話題",
    "全螢幕的電影好看嗎", "放大絕", "縮小差距", "我要靜音模式的人生", "黑暗模式的心情",
    "Spotify 好用嗎", "你會開 Safari 嗎", "YouTube 上有什麼好看的", "我昨天看了 YouTube",
]
# 這三句本來就會命中：使用者明說搜尋、來點音樂、聊天中的「繼續」（後者是 0019 背景音樂控制的設計，計畫 F3 維持現狀）
CHAT_HITS = ["我想搜尋人生的意義", "來點音樂吧", "繼續"]

ITEM_MISSES = [
    # E1
    "下面", "往下說說看", "往上看看天空",
    # E2
    "網頁是什麼", "螢幕是什麼做的", "畫面是什麼意思", "螢幕是什麼",
    # E4：只換詞組，不換單字
    "一條龍", "跳舞", "跳一下", "音量條很長",
    # F1
    "我想找人聊天", "找個時間出去玩", "找朋友聊天", "找機會出去走走", "找對象",
    # F2
    "放首歌給你聽", "放一首給你聽",
    # E3
    "TikTok 好玩嗎", "我昨天看了 TikTok", "Instagram 好用嗎", "Netflix 有什麼好看的", "Gmail 是什麼",
    # E8
    "好暗喔", "好安靜喔", "那邊", "好了", "好可愛", "對了",
    # E9
    "我把門鎖了", "鎖住我的心", "黑暗模式的心情", "鎖門了沒", "鎖上門", "喇叭好大聲",
    # E6
    "房間好暗", "太暗了看不清楚", "燈光暗一點", "好亮", "亮一點的房間",
    # E5
    "聲音好大", "外面好吵", "大聲說話", "小聲點說", "大聲一點說", "小聲一點講話",
    # E7
    "你會開 Safari 嗎", "Spotify 好用嗎", "可以聊聊天嗎", "可以幫我想一下嗎", "能不能陪我聊天嗎",
    # 守門：否定、敘述、提問
    "不要往下", "別大聲一點", "我昨天往下滑", "剛剛小聲一點了", "不要亮一點", "可以不要鎖螢幕嗎",
]


@pytest.mark.parametrize("text", list(dict.fromkeys(CHAT_MISSES + ITEM_MISSES)))
def test_coverage_misses(text):
    assert all(m is None for m in fast_matches(text)), text


def test_chat_probe_is_the_56_sentences_from_the_plan():
    assert len(CHAT_MISSES) + len(CHAT_HITS) == 56 and not set(CHAT_MISSES) & set(CHAT_HITS)


@pytest.mark.parametrize("text", CHAT_HITS)
def test_chat_sentences_that_are_still_commands(text):
    assert actions(text) is not None, text


# ---------- 純函式：match() 不碰網路、LLM、子程序（紅線 1）----------
def test_match_stays_pure_for_new_rules(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("match() 不得執行任何外部指令"))
    for text, _ in HITS:
        fast_matches(text)
    for text in ITEM_MISSES:
        fast_matches(text)


def test_volume_step_is_not_visible_to_llm():
    assert "volume_step" not in {t["function"]["name"] for t in r.TOOLS_SCHEMA}
    assert r.validate_tool_call("volume_step", {"direction": "up"})[1] == "未知工具：volume_step"


# ---------- 各項的細節 ----------
@pytest.mark.parametrize("text,expected", [
    ("好幫我開 Safari", "開 Safari"), ("好那幫我開 Safari", "開 Safari"), ("OK 幫我開 Safari", "開 Safari"),
    ("好的麻煩開 Safari", "開 Safari"),
    ("好暗喔", "好暗"), ("那邊", "那邊"), ("好了", "好了"), ("對了", "對了"),          # E8：後面沒接幫我／麻煩／請／可以就不當應聲
    ("把 Terminal 開起來", "打開Terminal"), ("叫 Safari 出來", "打開Safari"),          # E9
])
def test_canonicalize_leading_acknowledgement_and_open_phrases(text, expected):
    assert r.canonicalize_clause(text) == expected


@pytest.mark.parametrize("text,home", [
    ("幫我開TikTok", "https://www.tiktok.com"), ("開 Instagram", "https://www.instagram.com"),
    ("開 Netflix", "https://www.netflix.com"), ("開 Gmail", "https://mail.google.com"), ("開 get hub", "https://github.com"),
])
def test_new_sites_open_their_home_page(monkeypatch, sh, text, home):
    from support.fakes.cloud import forbid_cloud
    forbid_cloud(monkeypatch)
    out = r.process_voice_command(text)
    assert sh == [["open", home]] and out["steps"][0]["kind"] == "fast" and out["steps"][0]["status"] == "ok"


def test_google_alone_is_still_the_chrome_app_not_gmail(monkeypatch, sh):
    from support.fakes.cloud import forbid_cloud
    forbid_cloud(monkeypatch)
    r.process_voice_command("開 Google")
    assert sh == [["open", "-a", "Google Chrome"]]


def test_polite_request_is_removed_only_when_the_rest_is_a_command_and_still_guarded():
    assert actions("可以幫我開小算盤嗎") == [app("Calculator")]
    # 去掉頭尾後仍要過守門：否定、敘述、提問照舊不收
    for text in ("可以幫我不要鎖螢幕嗎", "可以幫我開小算盤了嗎", "可以幫我想一下嗎"):
        assert all(m is None for m in fast_matches(text)), text


def test_music_give_you_listen_is_rejected_but_give_me_listen_is_kept():
    assert all(m is None for m in fast_matches("放首歌給你聽"))
    assert actions("放首歌給我聽") == [play("")]


def test_find_keeps_file_objects():
    for text in ("找 PDF", "找昨天下載的檔案", "找工作報告", "找履歷"):
        assert actions(text) is not None, text
