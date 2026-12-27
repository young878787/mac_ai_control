"""音樂（osapi.media 的 Windows 實作）：系統的播放控制（GSMTC）與瀏覽器分頁。
播放、暫停分開送，不用切換；要控制哪個來源不能確定時不動作。只有歌名，沒有 YouTube 的影片編號。"""
import time
from typing import List, NamedTuple, Optional, Tuple

from mac_ai.router.text.context import FrontContext, NowPlaying
from mac_ai.router.windows import apps, front as win

_CALL_TIMEOUT_S = 2.0  # 每一次系統呼叫的上限（實測列出來源約 11 ms）
_CONFIRM_WAIT_S = 1.0  # 送出播放／暫停後，最多等這麼久確認狀態真的變了
_LOADING_S = 10.0  # 開了播放頁之後，這段時間內還沒看到它開始播，就當成還在載入
_LOAD_WAIT_S = 3.0  # 還在載入時最多等這麼久
_COMPLETED = 1  # AsyncStatus
_CHANGING, _PLAYING, _PAUSED = 2, 4, 5  # GlobalSystemMediaTransportControlsSessionPlaybackStatus
_COMMANDS = {  # 動作 → (要看的能力, 要呼叫的方法)
    "next": ("is_next_enabled", "try_skip_next_async"), "prev": ("is_previous_enabled", "try_skip_previous_async"),
    "pause": ("is_pause_enabled", "try_pause_async"), "resume": ("is_play_enabled", "try_play_async"),
}
_BROWSER_SOURCES = {"chrome": "Google Chrome", "msedge": "Microsoft Edge"}  # 來源代號的開頭：chrome.exe、Chrome、MSEdge…
_HOW = "系統播放控制"
_opened_at: Optional[float] = None  # 最近一次開播放頁的時間；看到它開始播就清掉


class _Source(NamedTuple):
    session: object  # 只在 win.com() 區塊內使用
    app: str  # 標準名稱
    status: int


def _finish(op):
    """等一個 WinRT 非同步操作；逾時就取消並丟 OSError"""
    if int(op.wait(_CALL_TIMEOUT_S)) != _COMPLETED:
        op.cancel()
        raise OSError("系統播放控制沒有回應")
    return op.get_results()


def _app_of(source: str) -> str:
    """來源代號（AUMID 或執行檔名）→ 標準名稱"""
    known = _BROWSER_SOURCES.get(source.split(".")[0].lower())
    return known or next((name for name, item in apps._items.items() if item.aumid == source), None) or win.app_name(source)


def _status(session) -> int:
    info = session.get_playback_info()
    return int(info.playback_status) if info is not None else 0


def _read() -> List[_Source]:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
    return [_Source(s, _app_of(s.source_app_user_model_id), _status(s)) for s in _finish(Manager.request_async()).get_sessions()]


def _having(sources: List[_Source], status: int) -> List[_Source]:
    return [s for s in sources if s.status == status]


def _sources() -> Optional[List[_Source]]:
    """目前的播放來源；剛開的播放頁還沒開始播、或有來源正在切換而且沒有別的在播，就是還在載入，回 None"""
    global _opened_at
    found = _read()
    if _opened_at is not None and time.monotonic() - _opened_at < _LOADING_S:
        def started() -> bool:
            nonlocal found
            found = _read()
            return bool(_having(found, _PLAYING))
        if not win.wait_until(started, _LOAD_WAIT_S):
            return None
    _opened_at = None
    return None if _having(found, _CHANGING) and not _having(found, _PLAYING) else found


def _only(found: List[_Source], front: Optional[FrontContext]) -> Optional[_Source]:
    """要控制的來源：只有一個就是它；不只一個時看哪個是最前面的 App；還是不能確定回 None"""
    if len(found) > 1 and front is not None:
        found = [s for s in found if s.app == front.app]
    return found[0] if len(found) == 1 else None


def _send(source: _Source, command: str) -> str:
    """送出一個動作 → ok／disabled／error／unconfirmed"""
    ability, method = _COMMANDS[command]
    info = source.session.get_playback_info()
    if info is None or not getattr(info.controls, ability):
        return "disabled"
    if not _finish(getattr(source.session, method)()):
        return "error"
    want = {"pause": _PAUSED, "resume": _PLAYING}.get(command)
    return "ok" if want is None or win.wait_until(lambda: _status(source.session) == want, _CONFIRM_WAIT_S) else "unconfirmed"


def _control(op: str, front: Optional[FrontContext]) -> Tuple[str, str, str]:
    found = _sources()
    if found is None:
        return "loading", "", ""
    playing, paused = _having(found, _PLAYING), _having(found, _PAUSED)
    if (op == "pause" and paused and not playing) or (op == "resume" and playing):
        return "already", "gsmtc", _HOW
    candidates = playing or paused  # 有在播的就只看在播的：不會讓第二個來源也開始播
    if not candidates:
        return "none", "", ""
    target = _only(candidates, front)
    if target is None:
        return "ambiguous", "", ""
    command = ("pause" if playing else "resume") if op == "toggle" else op
    return _send(target, command), "gsmtc" if target.app in win.BROWSERS else "gsmtc_other", _HOW


def control(plan: dict, op: str, front: Optional[FrontContext]) -> Tuple[str, str, str]:
    try:
        with win.com():
            return _control(op, front)
    except (OSError, ImportError, win.COMError):
        return "error", "", ""


# ---------- 點歌 ----------
def _browser() -> str:
    """點歌用的瀏覽器：開著的 Chrome／Edge 裡最近用過的（視窗由前到後）；都沒開回空字串，用預設瀏覽器"""
    try:
        return next((name for name in (win.app_name(w.exe) for w in win.windows()) if name in win.BROWSERS), "")
    except OSError:
        return ""


def _pause_all() -> str:
    """暫停所有正在播放的來源並確認停了 → 不能開新歌的原因，空字串＝可以開"""
    try:
        with win.com():
            found = _sources()
            if found is None:
                return "上一首還在載入，等一下再說一次"
            stuck = [s for s in _having(found, _PLAYING) if _send(s, "pause") != "ok"]
            return "目前的音樂停不下來，先不開新的，避免兩首同時播" if stuck else ""
    except (OSError, ImportError, win.COMError):
        return "讀不到目前的播放狀態，先不開新的，避免兩首同時播"


def play_url(url: str) -> Tuple[bool, str, str]:
    """先暫停、確認停了，才開新分頁（改不了舊分頁的網址，所以每次都是新分頁）"""
    global _opened_at
    browser = _browser()
    reason = _pause_all()
    if reason:
        return False, reason, browser
    ok, err = apps.open_url(url, browser or None)
    if not ok:
        return False, err, browser
    _opened_at = time.monotonic()
    return True, "new", browser


def open_page(url: str) -> Tuple[bool, str]:
    return apps.open_url(url, _browser() or None)


def now_playing() -> Optional[NowPlaying]:
    """唯一一個在播的（都沒在播就看唯一一個暫停的）來源；不是瀏覽器就不是點歌開的，回 None"""
    try:
        with win.com():
            found = _sources() or []
            source = _only(_having(found, _PLAYING) or _having(found, _PAUSED), None)
            if source is None or source.app not in win.BROWSERS:
                return None
            info = _finish(source.session.try_get_media_properties_async())
            return NowPlaying(title=info.title, artist=info.artist) if info is not None and info.title else None
    except (OSError, ImportError, win.COMError):
        return None
