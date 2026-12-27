"""瀏覽器工具：開網址或 Google 搜尋、分頁操作。"""
import urllib.parse
from typing import Optional

from mac_ai.router.osapi import apps, uia


def google_search_url(query: str) -> str:
    return f"https://www.google.com/search?q={urllib.parse.quote(query)}"


def web_search_or_open_url(query: str, browser: Optional[str] = None) -> str:
    """使用瀏覽器開啟網址或進行 Google 搜尋；browser 由執行上下文帶入（剛開啟的瀏覽器），未指定則用預設瀏覽器"""
    if query.startswith("http://") or query.startswith("https://"):
        url = query
    else:
        url = google_search_url(query)
    ok, err = apps.open_url(url, browser)
    return f"✅ 已開啟瀏覽器搜尋：{query}" if ok else f"❌ 開啟瀏覽器失敗（{err}）"


_TAB_DONE_TEXT = {"new": "已開新分頁", "close": "已關閉目前分頁", "reload": "已重新整理", "next": "已切到下一個分頁", "previous": "已切到上一個分頁"}


def browser_tab(action: str, browser: Optional[str] = None) -> str:
    """瀏覽器的分頁操作（new／close／reload／next／previous）；browser 由執行上下文帶入。
    macOS 可以操作背景的 Safari／Google Chrome；Windows 只能操作最前面的 Google Chrome／Microsoft Edge"""
    if action not in _TAB_DONE_TEXT:
        return f"⚠️ 未知的分頁動作：{action}"
    status, target, err = uia.browser_tab(action, browser)
    done = _TAB_DONE_TEXT[action]
    if status == "ok":
        return f"✅ {target}：{done}"
    if status == "no_browser":
        return "❌ 找不到可操作的瀏覽器（支援 Safari、Google Chrome，請先開啟）" + (f"（{err}）" if err else "")
    if status == "not_front":
        return f"⚠️ 最前面的不是{target or '可操作的瀏覽器'}，沒有{done[1:]}（支援 Google Chrome、Microsoft Edge，請先切到瀏覽器）"
    if status in uia.BLOCKED:
        return uia.BLOCKED[status].format(app=target, label=done[1:])
    return f"❌ 分頁操作失敗：{target}（{err}）"
