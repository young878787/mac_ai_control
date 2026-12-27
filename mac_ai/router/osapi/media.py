"""音樂：開播放頁、控制正在播放的音樂、讀正在播放的是哪一首。"""
from typing import Optional, Tuple

from mac_ai import config
from mac_ai.router.text.context import FrontContext, NowPlaying


def _impl():
    if config.WINDOWS:
        from mac_ai.router.windows import media
    else:
        from mac_ai.router.macos import media
    return media


def play_url(url: str) -> Tuple[bool, str, str]:
    """開啟點歌的播放頁 → (成功?, 做法 reuse／new 或失敗原因, 瀏覽器)。macOS 改用舊的音樂分頁；Windows 先暫停正在播放的，再開新分頁"""
    return _impl().play_url(url)


def open_page(url: str) -> Tuple[bool, str]:
    """在點歌用的瀏覽器開一頁（搜尋結果頁）→ (成功?, 失敗原因)"""
    return _impl().open_page(url)


def control(plan: dict, op: str, front: Optional[FrontContext]) -> Tuple[str, str, str]:
    """控制正在播放的音樂 → (狀態, 來源, 做法)。op：next／prev／pause／resume／toggle；plan 是詞庫的 background（macOS 的按鈕與媒體鍵）。
    狀態 ok／already（已經是目標狀態，沒有動作）／none（沒有音樂）；Windows 另有 ambiguous（不確定是哪個來源）／loading／disabled／unconfirmed／error"""
    return _impl().control(plan, op, front)


def now_playing() -> Optional[NowPlaying]:
    """正在播放的歌；沒有、讀不到或不確定是哪個來源回 None"""
    return _impl().now_playing()
