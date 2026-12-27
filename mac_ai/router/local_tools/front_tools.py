"""前景視窗的工具：站內搜尋（context_search）與常用功能（front_action，詞庫 app_shortcuts）。
播放控制在前景不支援時改控制背景的音樂（music_tools）。"""
import urllib.parse
from typing import List, Optional

from mac_ai import config
from mac_ai.config import EXTERNAL_TIMEOUT_S
from mac_ai.router.macos import native
from mac_ai.router.osapi import front as os_front, uia
from mac_ai.router.text import context
from mac_ai.router.exec.actions import _dispatch
from mac_ai.router.exec.exec_context import ExecContext, _skipped, front_context, front_site, mark_page
from mac_ai.router.local_tools.music_tools import _background_control, _control_op, _record_control
from mac_ai.router.macos.proc import _run
from mac_ai.router.text.lexicon import app_label


_BLOCKED = {  # 沒有動作或沒有完成的原因（狀態見 osapi.uia.run_binding）
    "elevated": "⚠️ {app} 的權限比助手高（以系統管理員執行），助手不能操作，沒有執行「{label}」",
    "ime": "⚠️ 注音輸入法會攔走這個按鍵，請先切換成英數，沒有執行「{label}」",
    "old_version": "⚠️ 這個版本的 {app} 沒有可確認的快捷鍵，沒有執行「{label}」",
    "held": "⚠️ 你正按著鍵盤上的修飾鍵，沒有執行「{label}」",
    "still_open": "⚠️ 已請 {app} 關閉視窗，但視窗還開著，可能在等你決定要不要存檔",
}


# ---------- 前景視窗：站內搜尋、常用功能 ----------
def context_search(query: str, ctx: Optional[ExecContext] = None) -> str:
    """沒指定瀏覽器的搜尋：前景瀏覽器停在詞庫 sites 的網站就用站內搜尋（開新分頁），其餘照一般的網頁搜尋。
    同句剛開的瀏覽器優先於前景（『打開 Chrome 搜尋 X』不會被前景的網站帶走）"""
    ctx = ctx or ExecContext()
    if "browser" in ctx.failed:
        return _skipped("context_search")
    if not ctx.last_browser and not query.startswith(("http://", "https://")):
        site = front_site(ctx)
        if site is not None:
            url = site["search_url"].replace("{q}", urllib.parse.quote(query))
            ok, err = _run(["open", "-a", ctx.front.app, url], EXTERNAL_TIMEOUT_S)
            res = f"✅ 已在 {site['name']} 搜尋：{query}" if ok else f"❌ 開啟瀏覽器失敗（{err}）"
            mark_page(ctx, res)
            return res
    return _dispatch("web_search_or_open_url", {"query": query}, ctx)


def _still_front(front: context.FrontContext) -> bool:
    """重讀前景：還是同一個 App、同一個視窗（視窗編號只有 Windows 有）"""
    now = os_front.read_front()
    return now is not None and (now.pid, now.window) == (front.pid, front.window)


def front_action(id: str, fallback: Optional[List[list]] = None, direction: Optional[str] = None,
                 ctx: Optional[ExecContext] = None) -> str:
    """執行常用功能（見 _front_action）；播放控制成功後另外寫一筆事件（_record_control），不影響控制鏈的結果"""
    res = _front_action(id, fallback, direction, ctx)
    if ctx is not None:
        _record_control(ctx)
    return res


def _front_action(id: str, fallback: Optional[List[list]] = None, direction: Optional[str] = None,
                  ctx: Optional[ExecContext] = None) -> str:
    """對最前面的 App 執行詞庫 app_shortcuts 定義的常用功能（底層做法見 osapi.uia）。這個功能不支援目前的 App 時：
    有 fallback（加上前景判斷之前的原動作，例如『開終端機』→ 開 Terminal.app）就執行它；有 background（播放控制）
    就改控制背景的音樂（見 _background_control；direction＝pause／resume，只有 Fast Path 的說法會帶）；否則回報、什麼都不做"""
    ctx = ctx or ExecContext()
    entry = context.on_platform(context.SHORTCUTS[id])
    front = front_context(ctx)
    site = None
    if front is not None and front.kind == "browser" and context.needs_site(entry):
        hit = front_site(ctx)
        site = hit["name"] if hit else None
    binding = context.pick_binding(entry, front, site)
    if binding is not None and direction:  # 暫停／繼續：前景是 Music／Spotify／YouTube 分頁時依方向下指令，不切換
        binding = {**binding, **binding.get("by_direction", {}).get(direction, {})}
    if binding is None:
        if ctx.step is not None:
            ctx.step["context"]["used"] = False
        if "background" in entry:
            return _background_control(entry, direction, ctx)
        if fallback:
            return "；".join(_dispatch(name, dict(args), ctx) for name, args in fallback)
        if front is None:
            return f"⚠️ 不知道要操作哪個視窗（讀不到最前面的 App），沒有執行「{entry['label']}」"
        return f"⚠️ 目前最前面的是 {app_label(front.app)}，「{entry['label']}」只支援{entry['scope']}"
    app = app_label(front.app)
    status, method = uia.run_binding(front, binding, lambda: _still_front(front))
    if ctx.step is not None:
        ctx.step["context"]["method"] = method
    if status == "ok":
        if ctx.step is not None and "background" in entry:  # 播放控制：記下做法（前景是 Music／Spotify 用 App 指令，YouTube 分頁用按鈕）
            ctx.step["control"] = {"op": _control_op(id, direction), "source": "app" if method == "App 指令" else "ax"}
        return f"✅ {app}：{entry['label']}"
    if status == "disabled":
        return f"⚠️ {app} 目前不能「{entry['label']}」（選單項目停用）"
    if status == "missing":
        if direction and binding.get("done_when") and native.button_label(front.pid, binding["done_when"]):  # 要暫停而畫面上是『播放』：已經是目標狀態，不動作
            if ctx.step is not None:
                ctx.step["control"] = {"op": _control_op(id, direction), "source": "ax", "already": True}
            return f"✅ {app}：{entry['background'][direction]['label']}：已經是這個狀態"
        return f"❌ {entry['label']}失敗：{app} 找不到可操作的{method}"
    if status == "front_changed":
        return f"❌ 最前面的 App 已經不是 {app}，沒有執行「{entry['label']}」"
    if status in _BLOCKED:
        return _BLOCKED[status].format(app=app, label=entry["label"])
    return f"❌ {entry['label']}失敗：{app}（{method}{'' if config.WINDOWS else '；請確認已授權輔助使用'}）"
