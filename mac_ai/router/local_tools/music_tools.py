"""音樂：點歌（play_media）、開啟／重複使用 YouTube 合輯分頁、背景音樂控制、播放事件與回饋（換一首、喜歡／不要再放、我最常聽什麼）。"""
import sqlite3
import time
import urllib.parse
from typing import List, Optional, Tuple

from mac_ai.router.osapi import media
from mac_ai.router.state import music_prefs, prefs_db
from mac_ai.router.text import context
from mac_ai.router.web import youtube_client
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.state.prefs_db import _db_call


# ---------- 點歌：開啟／重複使用 YouTube 合輯分頁（計畫 §4.2 第 7 點）----------
_MUSIC_WATCH_URL = "https://www.youtube.com/watch?v={id}&list=RD{id}"


def music_watch_url(video_id: str) -> Optional[str]:
    """YouTube 合輯網址；video_id 不是合法的 11 字元編號回 None（外部輸入不可信，不能進 osascript 或 open 的參數）"""
    return _MUSIC_WATCH_URL.format(id=video_id) if youtube_client.valid_video_id(video_id) else None


def open_music_video(video_id: str) -> Tuple[bool, str, str]:
    """開啟點歌的影片 → (成功?, 做法 reuse／new 或失敗原因, 瀏覽器)；做法見 osapi.media.play_url"""
    url = music_watch_url(video_id)
    return media.play_url(url) if url is not None else (False, "影片編號格式不合法", "")


# ---------- 背景音樂控制（下一首、上一首、暫停、繼續；前景沒有對應的綁定時）----------
_CONTROL_FAILED = {  # 狀態見 osapi.media.control
    "none": "⚠️ 找不到正在播放的音樂",
    "ambiguous": "⚠️ 不只一個程式有音樂，不確定要控制哪一個，沒有執行「{label}」",
    "loading": "⚠️ 音樂還在載入，沒有執行「{label}」，等一下再說一次",
    "disabled": "⚠️ 目前播放的內容不支援「{label}」",
    "unconfirmed": "❌ {label}失敗：送出後播放狀態沒有改變",
    "error": "❌ {label}失敗：讀不到或不能控制系統的播放狀態",
}


def _control_op(id: str, direction: Optional[str]) -> str:
    """寫進 ctx.step["control"]["op"] 的操作名稱：next／prev／pause／resume／toggle（沒有方向的播放／暫停）"""
    return direction or {"next_track": "next", "prev_track": "prev"}.get(id, "toggle")


def _background_control(entry: dict, direction: Optional[str], ctx: ExecContext) -> str:
    """前景沒有對應的綁定時控制正在播放的音樂（做法與順序見 osapi.media.control）。
    成功時結果記在 ctx.step["control"]＝{op, source}；不確定要控制誰就不動作，回 ⚠️"""
    spec = entry["background"]
    plan = spec.get(direction or "default") or spec["default"]
    op = _control_op(entry["id"], direction)
    status, source, how = media.control(plan, op, ctx.front)
    if status not in ("ok", "already"):
        return _CONTROL_FAILED[status].format(label=plan["label"])
    already = status == "already"
    if ctx.step is not None:
        ctx.step["control"] = {"op": op, "source": source, **({"already": True} if already else {})}
        ctx.step["context"]["method"] = how
    return f"✅ {plan['label']}" + ("：已經是這個狀態" if already else "") + f"（{how}）"


# ---------- 點歌（play_media，計畫 §4.2）----------
NO_DB_FAVORITE_MESSAGE = "⚠️ 偏好資料庫還沒準備好，沒辦法播常聽的歌；說『我想聽』加歌名"


def _video_row(conn: sqlite3.Connection, video_id: str) -> Tuple[str, str]:
    row = conn.execute("SELECT title, channel FROM videos WHERE video_id=?", (video_id,)).fetchone()
    return ((row[0] or ""), (row[1] or "")) if row else ("", "")


def _played(title: str, channel: str, video_id: str) -> str:
    return f"✅ 播放：{title or video_id}" + (f"（{channel}）" if channel else "")


def _play_favorite(conn: Optional[sqlite3.Connection], utterance: str, now: float, t0: float, info: dict) -> str:
    """query 是空字串：播常聽的歌（只讀資料庫、不連網）。沒有紀錄回 NO_HISTORY_MESSAGE（S6）"""
    if conn is None:
        return NO_DB_FAVORITE_MESSAGE
    t = time.perf_counter()
    fav = _db_call(info, music_prefs.favorite, conn, now, prefs_db._rng)
    info["db_ms"] = (time.perf_counter() - t) * 1000
    if fav is None or not youtube_client.valid_video_id(fav.video_id):
        return music_prefs.NO_HISTORY_MESSAGE
    info["source"] = "cache"
    t = time.perf_counter()
    ok, how, browser = open_music_video(fav.video_id)
    info.update(open_ms=(time.perf_counter() - t) * 1000, tab=how if ok else "", browser=browser)
    latency = (time.perf_counter() - t0) * 1000
    t = time.perf_counter()
    _db_call(info, music_prefs.record_event, conn, "play", now=now, utterance=utterance, query="", video_id=fav.video_id,
             source="cache", latency_ms=latency, ok=ok)
    if ok:
        _db_call(info, music_prefs.learn_play, conn, query="", source="cache", title=fav.title, channel=fav.channel,
                 artists=None, now=now)
    info["db_ms"] += (time.perf_counter() - t) * 1000
    return _played(fav.title, fav.channel, fav.video_id) if ok else f"❌ 開啟 YouTube 失敗：{fav.title or fav.video_id}（{how}）"


def _learn_after_play(conn: sqlite3.Connection, info: dict, *, utterance: str, query: str, corrected: str, now: float,
                      latency: float, res: Optional["youtube_client.SearchResult"], video_id: str, source: str,
                      title: str, channel: str, candidates: List[str]) -> None:
    """播放成功之後的寫入：play 事件、videos、terms、快取（§4.2 第 9 點）"""
    _db_call(info, music_prefs.record_event, conn, "play", now=now, utterance=utterance, query=query,
             corrected=corrected if corrected != query else None, video_id=video_id, source=source, latency_ms=latency)
    if source == "cache":
        _db_call(info, music_prefs.learn_play, conn, query=corrected, source=source, title=title, channel=channel,
                 artists=None, now=now)
        return
    channel_id = next((v.channel_id for v in (res.web if res else []) if v.video_id == video_id), None)
    _db_call(info, music_prefs.upsert_video, conn, video_id, title, channel, channel_id or None, now)
    if source in ("mv", "ytm") and res is not None and res.hit is not None:  # terms 用 YouTube Music 的歌名與歌手（乾淨，不用清理）
        # ytm 的歌名取 pick：只說歌手時 hit.title 是歌手名，播的是卡片第一首
        _db_call(info, music_prefs.learn_play, conn, query=corrected, source=source, title=title if source == "ytm" else res.hit.title,
                 channel="、".join(res.hit.artists), artists=res.hit.artists, now=now, video_id=video_id)
    else:
        _db_call(info, music_prefs.learn_play, conn, query=corrected, source=source, title=title, channel=channel,
                 artists=None, now=now)
    _db_call(info, music_prefs.cache_put, conn, corrected, video_id, candidates, now)


def play_media(query: str = "", ctx: Optional[ExecContext] = None) -> str:
    """點歌（計畫 §4.2）：拼音矯正 → 快取 → InnerTube 搜尋（youtube_client.search）→ 開啟（找分頁改網址，沒有就開新分頁）→ 寫紀錄。
    query 空字串＝常聽的歌。資料庫準備好之前（prefs_db.MUSIC_DB.conn() 是 None）照常搜尋、播放，只是不矯正、不查快取、不寫任何紀錄。
    所有資料庫讀寫都在這個函式的呼叫端執行緒（command_worker）；搜尋的網路在 youtube_client 自己的執行緒，不碰資料庫。
    各階段耗時與來源記在 ctx.step["music"]：source、search_ms、open_ms、db_ms、tab、browser、errors"""
    t0 = time.perf_counter()
    step = ctx.step if ctx is not None and ctx.step is not None else {}
    info = step["music"] = {}
    utterance = (ctx.utterance if ctx is not None and ctx.utterance else query) or ""
    now = prefs_db._now()
    conn = prefs_db.MUSIC_DB.conn()
    query = query.strip()
    if not query:
        return _play_favorite(conn, utterance, now, t0, info)

    corrected, hit, versions = query, None, None
    t = time.perf_counter()
    if conn is not None:
        corrected = _db_call(info, music_prefs.correct, conn, query, now, utterance) or query
        hit = _db_call(info, music_prefs.cache_get, conn, corrected, now)
        versions = _db_call(info, music_prefs.client_versions, conn)
    info["db_ms"] = (time.perf_counter() - t) * 1000

    res: Optional[youtube_client.SearchResult] = None
    if hit is not None and youtube_client.valid_video_id(hit.video_id):  # 快取命中：不連網
        source, video_id, candidates = "cache", hit.video_id, hit.candidates
        title, channel = _db_call(info, _video_row, conn, video_id) or ("", "")
    else:
        t = time.perf_counter()
        res = youtube_client.search(corrected, versions=versions)
        info["search_ms"] = (time.perf_counter() - t) * 1000
        info["errors"] = dict(res.errors)
        if res.stale and conn is not None:  # InnerTube 回 4xx：標記需要更新 clientVersion（定時整理會抓）
            _db_call(info, music_prefs.maintenance_set, conn, music_prefs.KEY_CLIENT_UPDATE_NEEDED, "1")
        if res.pick is None:
            return _play_search_page(conn, res, info, utterance=utterance, query=query, corrected=corrected, now=now, t0=t0)
        source, video_id, candidates = res.pick.source, res.pick.video_id, res.pick.candidates
        title, channel = res.pick.title, res.pick.channel
    info["source"] = source
    if corrected != query:
        info["corrected"] = corrected

    t = time.perf_counter()
    ok, how, browser = open_music_video(video_id)
    info.update(open_ms=(time.perf_counter() - t) * 1000, tab=how if ok else "", browser=browser)
    latency = (time.perf_counter() - t0) * 1000
    if conn is not None:
        t = time.perf_counter()
        if ok:
            _learn_after_play(conn, info, utterance=utterance, query=query, corrected=corrected, now=now, latency=latency,
                              res=res, video_id=video_id, source=source, title=title, channel=channel, candidates=candidates)
        else:
            _db_call(info, music_prefs.record_event, conn, "play", now=now, utterance=utterance, query=query,
                     corrected=corrected if corrected != query else None, video_id=video_id, source=source,
                     latency_ms=latency, ok=False)
        info["db_ms"] += (time.perf_counter() - t) * 1000
    return _played(title, channel, video_id) if ok else f"❌ 開啟 YouTube 失敗：{title or video_id}（{how}）"


def _play_search_page(conn: Optional[sqlite3.Connection], res: "youtube_client.SearchResult", info: dict, *, utterance: str,
                      query: str, corrected: str, now: float, t0: float) -> str:
    """搜尋全部失敗：開 YouTube 搜尋結果頁並回 ⚠️（source＝page）。事件：play（source＝page）＋fallback（source 欄存各來源的失敗分類）"""
    info["source"] = "page"
    t = time.perf_counter()
    ok, err = media.open_page(res.url)
    info["open_ms"] = (time.perf_counter() - t) * 1000
    if conn is not None:
        latency = (time.perf_counter() - t0) * 1000
        _db_call(info, music_prefs.record_event, conn, "play", now=now, utterance=utterance, query=query,
                 corrected=corrected if corrected != query else None, source="page", latency_ms=latency, ok=ok)
        _db_call(info, music_prefs.record_event, conn, "fallback", now=now, query=query,
                 source=";".join(f"{k}={v}" for k, v in res.errors.items()), latency_ms=latency, ok=False)
    if not ok:
        return f"❌ 開啟 YouTube 搜尋頁失敗（{err}）"
    return f"⚠️ 找不到可以直接播放的結果，已開啟 YouTube 搜尋頁：{query}"


# ---------- 播放控制事件、換一首、喜歡／不要再放、我最常聽什麼（計畫 §4.3、§4.4）----------
_CONTROL_EVENTS = ("next", "prev", "pause", "resume")  # toggle（沒有方向的『播放』）不記：播放或暫停取決於當時狀態，讀不到，而且 events 沒有對應的 kind
NO_DB_MUSIC_MESSAGE = "⚠️ 偏好資料庫還沒準備好，這句沒有處理"
NO_RECENT_PLAY_MESSAGE = "⚠️ 找不到最近播放的歌，說『我想聽』加歌名"
NO_CANDIDATE_MESSAGE = "⚠️ 這首沒有其他候選可以換了，說『我想聽』加歌名重新找"
NO_MUSIC_TAB_MESSAGE = "⚠️ 讀不到正在播放的音樂分頁，沒有記下"
UNKNOWN_SONG_MESSAGE = "⚠️ 對不上現在播的是哪一首點過的歌，沒有記下"


def _record_control(ctx: ExecContext) -> None:
    """控制鏈成功之後（ctx.step["control"] 有值）寫 next／prev／pause／resume 事件，source＝app／ax／mediakey。
    『已經是這個狀態』沒有動作、toggle 讀不到結果、
    gsmtc_other（不是瀏覽器在播，和點歌無關），都不記。播放後 30 秒內的第一個 next 會被 video_scores 扣分（S4）"""
    control = ctx.step.get("control") if ctx.step is not None else None
    if not control or control.get("already") or control["op"] not in _CONTROL_EVENTS or control["source"] == "gsmtc_other":
        return
    conn = prefs_db.MUSIC_DB.conn()
    if conn is not None:
        _db_call(ctx.step.setdefault("music", {}), music_prefs.record_event, conn, control["op"], now=prefs_db._now(),
                 utterance=ctx.utterance or None, source=control["source"])


def music_replace(ctx: Optional[ExecContext] = None) -> str:
    """換一首／不是這首（K7）：最近一次 play 事件給 query 與目前的影片；該 query 的候選清單（queries.results）裡，
    目前影片的下一筆就是要換的（第一次換第 2 筆、再換第 3 筆）。成功後快取改指向它並釘選、寫 replace 事件（舊歌名扣分）
    與 source＝replace 的 play 事件（query 沿用原本的，下一次換才找得到同一份候選）。常聽的歌（query 是空字串）沒有候選。不連網"""
    t0 = time.perf_counter()
    step = ctx.step if ctx is not None and ctx.step is not None else {}
    info = step["music"] = {}
    conn = prefs_db.MUSIC_DB.conn()
    if conn is None:
        return NO_DB_MUSIC_MESSAGE
    now = prefs_db._now()
    last = _db_call(info, lambda: conn.execute(
        "SELECT query, corrected, video_id FROM events WHERE kind='play' AND ok=1 AND video_id IS NOT NULL AND source<>'page' "
        "ORDER BY id DESC LIMIT 1").fetchone())
    key = ((last[1] or last[0] or "") if last else "").strip()
    if not key:
        return NO_RECENT_PLAY_MESSAGE
    hit = _db_call(info, music_prefs.cache_get, conn, key, now)
    cands = [c for c in (hit.candidates if hit else []) if youtube_client.valid_video_id(c)]
    current = last[2]
    nxt = cands[cands.index(current) + 1] if current in cands and cands.index(current) + 1 < len(cands) else None
    if nxt is None:
        return NO_CANDIDATE_MESSAGE
    info["source"] = "replace"
    t = time.perf_counter()
    ok, how, browser = open_music_video(nxt)
    info.update(open_ms=(time.perf_counter() - t) * 1000, tab=how if ok else "", browser=browser)
    title, channel = _db_call(info, _video_row, conn, nxt) or ("", "")
    if not ok:
        return f"❌ 開啟 YouTube 失敗：{title or nxt}（{how}）"
    t = time.perf_counter()
    old_title = (_db_call(info, _video_row, conn, current) or ("", ""))[0]
    _db_call(info, music_prefs.cache_repin, conn, key, nxt, now)
    _db_call(info, music_prefs.on_replace, conn, old_title, now, current)
    _db_call(info, music_prefs.record_event, conn, "play", now=now, utterance=ctx.utterance if ctx is not None else None,
             query=last[0], corrected=last[1], video_id=nxt, source="replace", latency_ms=(time.perf_counter() - t0) * 1000)
    info["db_ms"] = (time.perf_counter() - t) * 1000
    return f"✅ 換一首（第 {cands.index(nxt) + 1}／{len(cands)} 個候選）：{title or nxt}" + (f"（{channel}）" if channel else "")


def _video_in_tabs(playing: context.NowPlaying) -> Optional[str]:
    """音樂分頁目前播的 videoId（沒有回 None）。優先找 YouTube watch 網址帶 list=RD 的分頁（點歌開的合輯，播到下一首時網址會跟著變）：
    最近使用的視窗目前分頁是的話用它，否則第一個；都沒有才退而用最近使用視窗目前的 YouTube watch 分頁"""
    def vid(url: str, rd: bool) -> Optional[str]:
        if not context.is_music_url(url):
            return None
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url.strip()).query)
        v = (q.get("v") or [""])[0]
        if rd and not any(x.startswith("RD") for x in q.get("list", [])):
            return None
        return v if youtube_client.valid_video_id(v) else None

    return next((v for v in [vid(playing.current, True)] + [vid(u, True) for u in playing.tabs] + [vid(playing.current, False)] if v), None)


def music_feedback(kind: str, ctx: Optional[ExecContext] = None) -> str:
    """我喜歡這首（like）／不要再放這首（dislike）（K8）：讀正在播放的 videoId（Windows 只有歌名，用播放過的影片比對），
    交給 on_like／on_dislike（它們自己寫事件）。    讀不到就回 ⚠️、不寫事件。dislike 之後不會自動跳下一首"""
    if kind not in ("like", "dislike"):
        return f"❌ 不支援的回饋：{kind}"
    step = ctx.step if ctx is not None and ctx.step is not None else {}
    info = step["music"] = {}
    conn = prefs_db.MUSIC_DB.conn()
    if conn is None:
        return NO_DB_MUSIC_MESSAGE
    t = time.perf_counter()
    playing = media.now_playing()
    info["read_ms"] = (time.perf_counter() - t) * 1000
    video_id = _video_in_tabs(playing) if playing is not None else None
    if playing is not None and playing.title:
        video_id = _db_call(info, music_prefs.match_video, conn, playing.title, playing.artist)
        if video_id is None:
            return UNKNOWN_SONG_MESSAGE
    if video_id is None:
        return NO_MUSIC_TAB_MESSAGE
    title = (_db_call(info, _video_row, conn, video_id) or ("", ""))[0]
    _db_call(info, music_prefs.on_like if kind == "like" else music_prefs.on_dislike, conn, video_id, None, prefs_db._now())
    if "db_error" in info:
        return f"❌ 沒有記下（資料庫錯誤：{info['db_error']}）"
    info["feedback"] = {"kind": kind, "video_id": video_id}
    what = title or video_id
    return f"✅ 記下了，你喜歡：{what}" if kind == "like" else f"✅ 記下了，之後不會再自動放：{what}"


def music_top(ctx: Optional[ExecContext] = None) -> str:
    """我最常聽什麼（S8）：前 5 名歌手與歌曲，文字放進 ctx.replies（不呼叫 LLM）。沒有紀錄回 NO_HISTORY_MESSAGE"""
    conn = prefs_db.MUSIC_DB.conn()
    if conn is None:
        return NO_DB_MUSIC_MESSAGE
    ranked = _db_call({}, music_prefs.top, conn, prefs_db._now(), music_prefs.TOP_N)
    if ranked is None or not (ranked.artists or ranked.songs):
        return music_prefs.NO_HISTORY_MESSAGE
    lines = ["你最常聽的："]
    if ranked.artists:
        lines.append("歌手：" + "、".join(f"{i}. {a.name}" for i, a in enumerate(ranked.artists, 1)))
    if ranked.songs:
        lines.append("歌曲：" + "、".join(f"{i}. {x.title or x.video_id}" + (f"（{x.channel}）" if x.channel else "")
                                          for i, x in enumerate(ranked.songs, 1)))
    text = "\n".join(lines)
    if ctx is not None:
        ctx.replies.append(text)
    return f"✅ {text}"
