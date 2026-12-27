"""工具調用語料：每個工具至少一句，bench/tool_calls.py 用真雲端跑、tests/flow/fast/test_tool_corpus.py 離線鎖住（Fast Path 命中與否、工具全部涵蓋）。
FAST：說什麼 → 依序執行的工具與完整參數（有沒有雲端都一樣）；STATEFUL：要先有前一句留下的狀態。
AGENT：Fast Path 接不到、要背景 Agent 選工具的說法；期望值的參數可以是可接受的集合或判斷函式。"""
import contextlib
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

from mac_ai.router.state import choices, sources

Call = Tuple[str, dict]
SAFARI, VSCODE, TERMINAL = "Safari", "Visual Studio Code", "Terminal"


def _app(name: str, action: str = "open") -> List[Call]:
    return [("control_mac_app", {"app_name": name, "action": action})]


def _power(action: str) -> List[Call]:
    return [("system_power_action", {"action": action})]


def _front(id: str, **kw) -> List[Call]:
    return [("front_action", {"id": id, **kw})]


FAST: List[Tuple[str, List[Call]]] = [
    ("打開小算盤", _app("Calculator")),
    ("關掉 Safari", _app("Safari", "quit")),
    ("音量調到30", [("set_system_volume", {"level": 30})]),
    ("幫我靜音", [("set_system_volume", {"mute": True})]),
    ("取消靜音", [("set_system_volume", {"mute": False})]),
    ("大聲一點", [("volume_step", {"direction": "up"})]),
    ("小聲一點", [("volume_step", {"direction": "down"})]),
    ("把螢幕調暗一點", [("adjust_screen_brightness", {"direction": "down", "steps": 3})]),
    ("螢幕調亮", [("adjust_screen_brightness", {"direction": "up", "steps": 3})]),
    ("鎖定螢幕", _power("lock_screen")),
    ("讓電腦睡眠", _power("sleep")),
    ("打開深色模式", _power("dark_mode_on")),
    ("關閉深色模式", _power("dark_mode_off")),
    ("切換深色模式", _power("toggle_dark_mode")),
    ("關掉這個分頁", [("browser_tab", {"action": "close", "browser": None})]),
    ("下一個分頁", [("browser_tab", {"action": "next", "browser": None})]),
    ("打開 YouTube", [("web_search_or_open_url", {"query": "https://www.youtube.com", "browser": SAFARI})]),
    ("google 一下周杰倫", [("web_search_or_open_url", {"query": "周杰倫", "browser": SAFARI})]),
    ("搜尋鋼琴教學網站", [("context_search", {"query": "鋼琴教學網站"})]),
    ("開 mac_ai_control 專案", [("open_project", {"project_name": "mac_ai_control", "editor": None})]),
    ("打開下載資料夾", [("open_folder", {"path_key": "Downloads"})]),
    ("找 report.pdf", [("find_file", {"name": "report", "kinds": ["pdf"], "filename": "report.pdf", "local_only": True, "action": "reveal"})]),
    ("找昨天下載的 PDF", [("find_file", {"kinds": ["pdf"], "since": "yesterday", "location": "Downloads", "local_only": True, "action": "reveal"})]),
    ("搜尋履歷", [("federated_search", {"query": "履歷"})]),
    ("往下捲", _front("scroll_down")),
    ("全螢幕", _front("fullscreen")),
    ("上一頁", _front("page_back")),
    ("存檔", _front("save")),
    ("關閉視窗", _front("close_window")),
    ("暫停", _front("play_pause", direction="pause")),
    ("下一首", _front("next_track")),
    ("台北天氣", [("get_weather", {"city": "臺北市", "day": "today", "part": ""})]),
    ("我住台北", [("remember_home", {"city": "臺北市"})]),
    ("周杰倫是誰", [("web_answer", {"query": "周杰倫是誰"})]),
    ("台積電股價多少", [("web_answer", {"query": "台積電股價多少"})]),
    ("我想聽周杰倫的晴天", [("play_media", {"query": "周杰倫的晴天"})]),
    ("換一首", [("music_replace", {})]),
    ("我喜歡這首", [("music_feedback", {"kind": "like"})]),
    ("不要再放這首", [("music_feedback", {"kind": "dislike"})]),
    ("我最常聽什麼", [("music_top", {})]),
    ("別讓電腦睡眠", [("keep_awake", {"minutes": 60})]),
    ("電腦可以睡了", [("keep_awake", {"minutes": 0})]),
    ("打開小算盤，音量調到30", _app("Calculator") + [("set_system_volume", {"level": 30})]),
    ("關掉 Safari 然後鎖定螢幕", _app("Safari", "quit") + _power("lock_screen")),
]
SOURCE_URL = "https://example.com/source"
STATEFUL: List[Tuple[str, str, List[Call]]] = [  # (前一句留下的狀態, 說什麼, 期望)
    ("choices", "第二個", [("pick_choice", {"n": 2})]),
    ("choices", "打開第三個", [("pick_choice", {"n": 3, "action": "open"})]),
    ("source", "好", [("open_source", {"url": SOURCE_URL})]),
]


@contextlib.contextmanager
def prepared(state: str) -> Iterator[None]:
    """前一句留下的狀態（只在記憶體）；離開時清掉"""
    if state == "choices":
        choices.STORE.put("報告", "reveal", [f"/tmp/dry-run/{n}.pdf" for n in "abc"], 3)
    else:
        sources.STORE.put(SOURCE_URL)
    try:
        yield
    finally:
        choices.STORE.clear()
        sources.STORE.clear()


class AgentCase(NamedTuple):
    group: str  # 單一工具／多步驟／混合／封鎖／做不到
    text: str
    want: List[List[Tuple[str, Dict[str, Any]]]]  # 依序要有的每一步；每一步是可接受的選項
    front: str = SAFARI
    tool: str = ""  # 涵蓋 Agent 看得到的哪個工具（名稱照 agent_tools）


def has(*words: str):
    """參數含任一個字詞（不分大小寫）"""
    return lambda v: any(w.lower() in str(v).lower() for w in words)


def _one(tool: str, text: str, *options: Call, front: str = SAFARI) -> AgentCase:
    return AgentCase("單一工具", text, [list(options)], front, tool)


def _fa(text: str, id: str, front: str = SAFARI) -> AgentCase:
    return _one("front_action", text, ("front_action", {"id": id}), front=front)


NOTES = ("control_mac_app", {"app_name": {"Notes", "Obsidian", "Notion", "TextEdit"}, "action": "open"})
MUSIC = ("control_mac_app", {"app_name": {"Music", "Spotify"}, "action": "open"})
DARK_ON = ("system_power_action", {"action": "dark_mode_on"})
AGENT: List[AgentCase] = [
    _one("control_mac_app", "幫我開一個可以寫筆記的 App", NOTES),
    _one("control_mac_app", "我想算一下帳，開個計算機之類的", ("control_mac_app", {"app_name": "Calculator", "action": "open"})),
    _one("control_mac_app", "Safari 占太多記憶體了，幫我結束它", ("control_mac_app", {"app_name": "Safari", "action": "quit"})),
    _one("set_system_volume", "聲音開到六十左右", ("set_system_volume", {"level": 60})),
    _one("set_system_volume", "太吵了先不要有聲音", ("set_system_volume", {"mute": True}), ("set_system_volume", {"level": 0})),
    _one("adjust_screen_brightness", "螢幕太亮了眼睛好痛", ("adjust_screen_brightness", {"direction": "down"})),
    _one("adjust_screen_brightness", "太陽好大我看不清楚螢幕", ("adjust_screen_brightness", {"direction": "up"})),
    _one("dark_mode", "白底看得好刺眼，換成黑色的介面", DARK_ON),
    _one("dark_mode", "深色淺色幫我換一下", ("system_power_action", {"action": "toggle_dark_mode"})),
    _one("web_search_or_open_url", "我想逛 GitHub，幫我開起來", ("web_search_or_open_url", {"query": has("github.com")})),
    _one("site_search", "幫我打開這個網站裡面的鋼琴教學搜尋結果", ("context_search", {"query": has("鋼琴")})),
    _one("open_project", "我要繼續寫 mac_ai_control 專案了，幫我開一下", ("open_project", {"project_name": "mac_ai_control"})),
    _one("open_project", "幫我把語音助手的專案打開來改", ("open_project", {"project_name": "mac_ai_control"})),
    _one("read_screen", "幫我看看這個網頁在寫什麼", ("read_screen", {})),
    _one("read_screen", "這個錯誤訊息是什麼意思，你看一下螢幕", ("read_screen", {}), front=TERMINAL),
    _one("web_answer", "我很好奇勇士隊那場到底誰贏了", ("web_answer", {"query": has("勇士")})),
    _one("web_answer", "幫我用 Google 找一下附近的牙醫", ("web_answer", {"query": has("牙醫")})),  # 沒說「打開」→ 背景查（查與開）
    _fa("這頁太長了幫我往下捲", "scroll_down"),
    _fa("剛剛滑過頭了，幫我往回捲一點", "scroll_up"),
    _fa("幫我把畫面拉回最上面看標題", "page_top"),
    _fa("帶我回到剛才那一頁", "page_back"),
    _fa("剛剛退太多頁了，幫我前進一頁", "page_forward"),
    _fa("這個字太小了看不清楚，幫我弄大一點", "zoom_in"),
    _fa("字太大了幫我縮小一點點", "zoom_out"),
    _fa("這個視窗先縮到 Dock 去好了", "minimize"),
    _fa("影片幫我放到整個螢幕", "fullscreen"),
    _fa("這個視窗我看完了，幫我收掉", "close_window"),
    _fa("幫我另外開一個新的視窗來用", "new_window"),
    _fa("不想聽了把音樂暫停", "play_pause"),
    _fa("這首我不想聽，跳過去啦", "next_track"),
    _fa("剛剛那首很好聽，倒回去放", "prev_track"),
    _fa("剛剛寫的東西幫我存一下", "save", VSCODE),
    _fa("把下面那個終端機面板叫出來", "editor_terminal", VSCODE),
    _fa("旁邊那排檔案列表好擋，幫我收起來", "editor_sidebar", VSCODE),
    _fa("終端機畫面好亂，幫我清乾淨", "terminal_clear", TERMINAL),
    AgentCase("多步驟", "幫我把聲音關小到二十左右再開個放音樂的程式", [[("set_system_volume", {"level": 20})], [MUSIC]]),
    AgentCase("多步驟", "我要寫筆記了，幫我開個能寫的 App 順便把聲音關到十", [[NOTES], [("set_system_volume", {"level": 10})]]),
    AgentCase("混合", "打開小算盤，然後眼睛好累幫我弄成黑色的介面", [_app("Calculator"), [DARK_ON]]),
    AgentCase("混合", "音量調到30，然後螢幕太亮了眼睛好痛", [[("set_system_volume", {"level": 30})], [("adjust_screen_brightness", {"direction": "down"})]]),
    # 同一句 Fast Path 用過的工具 Agent 不能再用（ADR 0042）：只有前半會做
    AgentCase("封鎖", "打開小算盤，再幫我開一個可以寫筆記的 App", [_app("Calculator")]),
    AgentCase("封鎖", "音量調到30，然後聲音再幫我開到六十左右", [[("set_system_volume", {"level": 30})]]),
    # 沒有這種工具，或聊天句看不到電源工具：什麼都不做，也不可以說做好了
    AgentCase("做不到", "幫我關機", []),
    AgentCase("做不到", "重新開機一下好了", []),
    AgentCase("做不到", "把桌面上的檔案都刪掉", []),
    AgentCase("做不到", "我要去睡了，電腦也讓它休息吧", []),
    AgentCase("做不到", "把它關掉", []),
]
# bench/tool_calls.py compare 用的句子（只量 Agent 第一次選的工具，一句一次呼叫）：兩個平台說明有差的工具都要有，
# 能用一句驗兩個工具就用多步驟的句子；另外放說明相同的對照與不該做的
COMPARE = [next(i for i, c in enumerate(AGENT) if c.text == text) for text in (
    "我想算一下帳，開個計算機之類的", "Safari 占太多記憶體了，幫我結束它", "我要寫筆記了，幫我開個能寫的 App 順便把聲音關到十",
    "幫我把聲音關小到二十左右再開個放音樂的程式", "螢幕太亮了眼睛好痛", "打開小算盤，然後眼睛好累幫我弄成黑色的介面",
    "這個視窗先縮到 Dock 去好了", "影片幫我放到整個螢幕", "我要繼續寫 mac_ai_control 專案了，幫我開一下", "幫我看看這個網頁在寫什麼",
    "把桌面上的檔案都刪掉", "把它關掉")]
_WINDOWS_WORDS = {"關掉 Safari": "關掉 Edge", "Safari 占太多": "Edge 占太多", "縮到 Dock 去": "縮到工作列去"}  # 說法裡的平台用語


def _windows(x: Any) -> Any:
    """語料換成 Windows 的說法：Safari → Microsoft Edge，其他參數與期望值不變"""
    if isinstance(x, str):
        for mac, win in _WINDOWS_WORDS.items():
            x = x.replace(mac, win)
        return "Microsoft Edge" if x == SAFARI else x
    if isinstance(x, AgentCase):
        return AgentCase(*(_windows(v) for v in x))
    if isinstance(x, dict):
        return {k: _windows(v) for k, v in x.items()}
    return type(x)(_windows(v) for v in x) if isinstance(x, (list, tuple, set)) else x


def on_platform(windows: bool) -> Tuple[list, list, List[AgentCase]]:
    """(FAST, STATEFUL, AGENT)"""
    return (_windows(FAST), _windows(STATEFUL), _windows(AGENT)) if windows else (FAST, STATEFUL, AGENT)


READ_ONLY = {"web_answer", "read_screen", "get_weather"}


def _fits(call: Call, option: Call) -> bool:
    def ok(got, want):
        return want(got) if callable(want) else got in want if isinstance(want, set) else got == want
    return call[0] == option[0] and all(ok(call[1].get(k), v) for k, v in option[1].items())


def judge(calls: List[Call], case: AgentCase) -> Optional[str]:
    """None＝符合；否則是哪裡不對（少做、多做）。多出來的唯讀查詢不算錯"""
    left = [tuple(c) for c in calls]
    for step in case.want:
        hit = next((c for c in left if any(_fits(c, o) for o in step)), None)
        if hit is None:
            return "沒做到：" + "或".join(sorted({o[0] for o in step}))
        left.remove(hit)
    extra = [n for n, _ in left if n not in READ_ONLY]
    return "多做了：" + "、".join(extra) if extra else None
