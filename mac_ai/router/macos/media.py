"""音樂（osapi.media 的 macOS 實作）：在 Safari／Chrome 開 YouTube 合輯分頁、控制 Safari 背景的音樂、讀音樂分頁的網址。"""
from typing import Optional, Tuple

from mac_ai.config import CONTEXT_TIMEOUT_S, POLL_TIMEOUT_S
from mac_ai.router.macos.base import native
from mac_ai.router.macos.front import TAB_BROWSERS
from mac_ai.router.macos.base.proc import _run
from mac_ai.router.text.context import FrontContext, NowPlaying, is_music_url

# ---------- 點歌：開啟／重複使用 YouTube 合輯分頁 ----------
# 一支 osascript 在所有視窗找「YouTube 合輯分頁」（網址含 youtube.com/watch 與 list=RD）並當場改網址、切成該視窗的目前分頁；
# 找不到回 none，由呼叫端另外開新分頁。網址一律當 argv 傳（不拼進腳本）。Safari 沒在執行時直接回 none（不會把它開起來）。
# 0 個分頁的幽靈視窗（P0-8：關窗後 windows 清單還留一個）：URL of every tab 對它回空字串，不是 list，包成單一元素後略過
MUSIC_TAB_TIMEOUT_S = 3.0  # 找分頁改網址（實測 p50 約 0.2 s）與 open 的逾時
_SAFARI_MUSIC_TAB_SCRIPT = (
    "on run argv\n"
    "set theUrl to item 1 of argv\n"
    'if application "Safari" is running then\n'
    "try\n"
    'tell application "Safari"\n'
    "set allUrls to URL of every tab of every window\n"
    "repeat with i from 1 to count of allUrls\n"
    "set u to item i of allUrls\n"
    "if class of u is not list then set u to {u}\n"
    "repeat with j from 1 to count of u\n"
    "set s to item j of u\n"
    "if s is not missing value then\n"
    'if s contains "youtube.com/watch" and s contains "list=RD" then\n'
    "set URL of tab j of window i to theUrl\n"
    "set current tab of window i to tab j of window i\n"
    'return "reused"\n'
    "end if\n"
    "end if\n"
    "end repeat\n"
    "end repeat\n"
    "end tell\n"
    "end try\n"
    "end if\n"
    'return "none"\n'
    "end run"
)
_CHROME_MUSIC_TAB_SCRIPT = (
    "on run argv\n"
    "set theUrl to item 1 of argv\n"
    'if application "Google Chrome" is running then\n'
    "try\n"
    'tell application "Google Chrome"\n'
    "repeat with w in windows\n"
    "repeat with i from 1 to count of tabs of w\n"
    "set s to URL of tab i of w\n"
    'if s contains "youtube.com/watch" and s contains "list=RD" then\n'
    "set URL of tab i of w to theUrl\n"
    "set active tab index of w to i\n"
    'return "reused"\n'
    "end if\n"
    "end repeat\n"
    "end repeat\n"
    "end tell\n"
    "end try\n"
    "end if\n"
    'return "none"\n'
    "end run"
)
_MUSIC_TAB_SCRIPTS = {"Safari": _SAFARI_MUSIC_TAB_SCRIPT, "Google Chrome": _CHROME_MUSIC_TAB_SCRIPT}


def music_browser() -> str:
    """點歌用的瀏覽器：TAB_BROWSERS 裡第一個正在執行的（pgrep，不會啟動任何 App）；都沒開就用 Safari（要播放，啟動它是預期行為）"""
    for name in TAB_BROWSERS:
        if _run(["pgrep", "-x", name], CONTEXT_TIMEOUT_S)[0]:
            return name
    return TAB_BROWSERS[0]


def play_url(url: str) -> Tuple[bool, str, str]:
    """一支 osascript 找＋改網址（回 reused）；沒有音樂分頁、osascript 失敗或逾時就用 open -a 開新分頁（Safari 沒開時也會被啟動）"""
    browser = music_browser()
    ok, out = _run(["osascript", "-e", _MUSIC_TAB_SCRIPTS[browser], url], MUSIC_TAB_TIMEOUT_S)
    if ok and out.strip() == "reused":
        return True, "reuse", browser
    ok, err = _run(["open", "-a", browser, url], MUSIC_TAB_TIMEOUT_S)
    return (True, "new", browser) if ok else (False, err, browser)


def open_page(url: str) -> Tuple[bool, str]:
    ok, err = _run(["open", "-a", music_browser(), url], MUSIC_TAB_TIMEOUT_S)
    return ok, "" if ok else err


# ---------- 背景音樂 ----------
# 只有 Safari 的 YouTube watch 頁（含 music.youtube.com、list=RD 合輯）算「音樂分頁」：點歌（play_media）開的就是這種網址。
# 先確認 Safari 正在執行再讀網址（script 裡也擋一次），不會因為檢查而把 Safari 開起來；只回傳網址，不記錄。
# 一支腳本一次讀回：第一行 "C:" ＝最近使用的視窗目前分頁（讀不到就是空的），其後每行 "T:" ＝所有視窗的所有分頁。
# 逐個視窗各自 try：0 個分頁的幽靈視窗只會被略過，不會讓整支腳本失敗
_SAFARI_TABS_SCRIPT = (
    'if application "Safari" is running then\n'
    'tell application "Safari"\n'
    'set out to "C:"\n'
    'try\n'
    'set out to out & (URL of current tab of front window)\n'
    'end try\n'
    'try\n'
    'repeat with i from 1 to (count of windows)\n'
    'try\n'
    'repeat with u in (URL of every tab of window i)\n'
    'try\n'
    'set out to out & linefeed & "T:" & (u as text)\n'
    'end try\n'
    'end repeat\n'
    'end try\n'
    'end repeat\n'
    'end try\n'
    'return out\n'
    'end tell\n'
    'end if\n'
    'return ""'
)


def _safari_pid() -> int:
    """Safari 的行程編號；沒在執行回傳 0（pgrep 不會啟動任何 App）"""
    ok, out = _run(["pgrep", "-x", "Safari"], CONTEXT_TIMEOUT_S)
    first = out.split()[0] if ok and out.split() else ""
    return int(first) if first.isdigit() else 0


def _safari_music_state(out: str) -> Tuple[bool, bool]:
    """解析 _SAFARI_TABS_SCRIPT 的輸出 → (最近使用的視窗目前分頁是音樂分頁?, 任何視窗的任何分頁是音樂分頁?)"""
    lines = out.splitlines()
    current = bool(lines) and lines[0].startswith("C:") and is_music_url(lines[0][2:])
    return current, current or any(l.startswith("T:") and is_music_url(l[2:]) for l in lines[1:])


def control(plan: dict, op: str, front: Optional[FrontContext]) -> Tuple[str, str, str]:
    """依序嘗試，前一個成功就停：
    ① Safari 正在執行、最近使用的視窗目前顯示的是音樂分頁 → 輔助使用 API 按那個視窗的播放器按鈕（source=ax）
       （按不到時，如果代表『已經是目標狀態』的按鈕還在，例如要暫停而畫面上是『播放』，就不再動作）
    ② Safari 任何視窗的任何分頁是音樂分頁 → 送一次媒體鍵（source=mediakey；媒體鍵 play 是切換，所以①能確認狀態時絕不送）。
       沒有音樂分頁就不送：媒體鍵會被別的『正在播放』來源（Music 等）接走，等於誤控制
    只讀一次 Safari（_SAFARI_TABS_SCRIPT，同時給①②用）；最差耗時＝pgrep 1 s＋osascript 5 s＋輔助使用 API"""
    pid = _safari_pid()
    has_music_tab = False
    if pid:
        ok, out = _run(["osascript", "-e", _SAFARI_TABS_SCRIPT], POLL_TIMEOUT_S)
        current_is_music, has_music_tab = _safari_music_state(out) if ok else (False, False)
        if current_is_music:
            status = native.press_button_in_window(pid, plan["button"])
            if status == "ok":
                return "ok", "ax", "Safari 音樂分頁的按鈕"
            if status == "missing" and plan.get("done_when") and native.button_label(pid, plan["done_when"]):
                return "already", "ax", "Safari 音樂分頁的按鈕"
    if has_music_tab and native.post_media_key(plan["key"]) == "ok":
        return "ok", "mediakey", "媒體鍵"
    return "none", "", ""


def now_playing() -> Optional[NowPlaying]:
    """讀 Safari 的分頁網址。pgrep 確認 Safari 在執行才跑一支 osascript（不會啟動 Safari；幽靈視窗由腳本略過）"""
    if not _safari_pid():
        return None
    ok, out = _run(["osascript", "-e", _SAFARI_TABS_SCRIPT], POLL_TIMEOUT_S)
    if not ok:
        return None
    lines = out.splitlines()
    current = lines[0][2:] if lines and lines[0].startswith("C:") else ""
    return NowPlaying(current, tuple(l[2:] for l in lines[1:] if l.startswith("T:")))
