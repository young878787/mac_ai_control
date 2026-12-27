"""前景視窗上下文的共用部分（純函式與查表，不做 IO）：前景 App 的資料、詞庫的網站（sites）與常用功能（app_shortcuts）。
讀取前景在 osapi.front（macos／windows 各自實作），只在執行階段呼叫。"""
import re
import urllib.parse
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from mac_ai import config
from mac_ai.router.text.lexicon import LEXICON, _compact


@dataclass(frozen=True)
class FrontContext:
    app: str  # 詞庫的標準名稱；不在詞庫的用平台自己的名稱（macOS 是 .app 的檔名，Windows 是開始功能表的名稱或執行檔名）
    kind: str  # browser／editor／other
    pid: int = 0  # 行程編號（常用功能直接對這個行程下指令）；0＝不知道
    window: int = 0  # Windows 的視窗編號（HWND），只有平台層會用；macOS 是 0


@dataclass(frozen=True)
class FoundFiles:
    """檔案搜尋的結果（osapi.files.find）"""
    paths: List[str]  # 還沒排序的完整路徑
    error: str = ""  # 搜尋本身失敗的原因
    complete: bool = True  # False＝時間到了沒找完


@dataclass(frozen=True)
class FileWords:
    """檔案工具對使用者說的話裡，各平台不同的部分"""
    reveal: str
    refused: str
    scope: str


@dataclass(frozen=True)
class ShotWindow:
    """要截圖的視窗；id 只給平台層用（macOS 的 CGWindowNumber、Windows 的 HWND）"""
    id: int
    app: str
    title: str = ""


@dataclass(frozen=True)
class NowPlaying:
    """正在播放的歌：macOS 讀得到分頁網址，Windows 只讀得到歌名與歌手"""
    current: str = ""  # 最近使用的視窗目前分頁的網址
    tabs: Tuple[str, ...] = ()  # 所有分頁的網址
    title: str = ""
    artist: str = ""


# ---------- 網站（站內搜尋）----------
SITES: List[dict] = LEXICON.get("sites", [])


def parse_host(url: str) -> str:
    """網址 → 小寫 host（不含埠號）；不是 http(s) 網址回傳空字串。只留 host：路徑與查詢字串是瀏覽紀錄，不往外帶"""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return ""
    return (parts.hostname or "").lower() if parts.scheme in ("http", "https") else ""


def is_music_url(url: str) -> bool:
    """YouTube（含子網域，例如 music.youtube.com）的 /watch?v=…"""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    site = site_for((parts.hostname or "").lower()) if parts.scheme in ("http", "https") else None
    return bool(site and site["name"] == "YouTube" and parts.path == "/watch" and urllib.parse.parse_qs(parts.query).get("v"))


def _name_re(name: str) -> "re.Pattern":
    """網站名稱／別名的比對式。拉丁字母名稱要有詞邊界，且後面不能再接英數字詞（『YouTube Music』不是 YouTube、『my-youtube』也不是）；中文別名直接比對"""
    n = name.lower()
    if re.fullmatch(r"[a-z0-9 ._\-]+", n):
        return re.compile(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])(?!\s*[a-z0-9])")
    return re.compile(re.escape(n))


def site_names(site: dict) -> List[str]:
    return [site["name"], *site.get("aliases", [])]


def site_in(text: str) -> Optional[dict]:
    """句子裡明說的網站（名稱或別名，不分大小寫）；沒有、或同時提到兩個以上網站（對象不明）回傳 None。純函式，不做 IO"""
    low = text.lower()
    hit = [site for site in SITES if any(_name_re(n).search(low) for n in site_names(site))]
    return hit[0] if len(hit) == 1 else None


def site_exact(text: str) -> Optional[dict]:
    """整段文字剛好是某個網站的名稱或別名（不分大小寫）→ 該條目"""
    low = text.strip().lower()
    for site in SITES:
        if any(low == n.lower() for n in site_names(site)):
            return site
    return None


def site_for(host: str) -> Optional[dict]:
    """host（含子網域）→ 詞庫 sites 的條目"""
    for site in SITES:
        if any(host == h or host.endswith("." + h) for h in site["hosts"]):
            return site
    return None


# ---------- 常用功能（詞庫 app_shortcuts；執行方式見 local_actions.front_action）----------
SHORTCUTS: Dict[str, dict] = {e["id"]: e for e in LEXICON.get("app_shortcuts", [])}
SHORTCUT_PHRASES: Dict[str, str] = {_compact(p): e["id"] for e in SHORTCUTS.values() for p in e["phrases"]}
# 說法本身帶方向的（play_pause 的『暫停』『繼續』）：背景控制時要分得出『暫停』與『繼續』，不能單純切換
SHORTCUT_DIRECTIONS: Dict[str, str] = {_compact(p): d for e in SHORTCUTS.values() for d, ps in e.get("directions", {}).items() for p in ps}


def on_platform(entry: dict) -> dict:
    """這個功能在目前平台的 bindings 與 scope（支援的 App）：Windows 看詞庫的 windows 欄位"""
    return {**entry, **entry["windows"]} if config.WINDOWS else entry


def needs_site(entry: dict) -> bool:
    return any("site" in b["when"] for b in on_platform(entry)["bindings"])


def pick_binding(entry: dict, front: Optional[FrontContext], site: Optional[str] = None) -> Optional[dict]:
    """依前景 App 選按鍵（第一個符合的）；沒有符合的回傳 None（這個功能不支援目前的 App）"""
    if front is None:
        return None
    for b in on_platform(entry)["bindings"]:
        when = b["when"]
        if "kind" in when and when["kind"] != front.kind:
            continue
        if "apps" in when and front.app not in when["apps"]:
            continue
        if "site" in when and when["site"] != site:
            continue
        return b
    return None
