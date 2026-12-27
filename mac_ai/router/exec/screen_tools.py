"""讀畫面（read_screen）：等網頁載入 → 截圖 → 縮圖 → 雲端看圖。只有背景 Agent 會呼叫（ADR 0042）。"""
import base64
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional

from mac_ai import config
from mac_ai.config import CLOUD_IMAGE_MAX_BYTES
from mac_ai.router.llm import cloud_client
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.osapi import capture
from mac_ai.router.text.lexicon import app_label


PAGE_SETTLE_S = 1.0  # 開網頁後至少等這麼久才開始問「載入完了嗎」（避免讀到舊頁面的 loading=false）
PAGE_LOAD_MAX_S = 8.0
PAGE_FIXED_WAIT_S = 2.5  # 查不到載入狀態的瀏覽器（macOS 是 Chrome 以外的，Windows 是全部），固定等待
SCREEN_MAX_PX = 1280
# 說到「頁面／網頁」就只截前景瀏覽器的視窗（被其他視窗擋住也截得到）；明說螢幕、截圖、畫面截整個主螢幕；
# 都沒說（「這張圖在寫什麼」）macOS 截整個主螢幕，Windows 只截最前面的視窗（見 osapi.capture.pick）
_PAGE_WORDS_RE = re.compile(r"頁|網站")
_SCREEN_WORDS_RE = re.compile(r"螢幕|畫面|截|桌面|screen", re.IGNORECASE)
SCREEN_QUESTION = "這個畫面在顯示什麼？用繁體中文條列重點，最多 5 點。"  # 沒有使用者原句時的問題


def _wait_for_page(ctx: ExecContext) -> None:
    pending = ctx.page_pending
    if not pending:
        return
    elapsed = time.monotonic() - pending["t"]
    # 以下 sleep 是例外（no-sleep-in-router）：同句剛開網頁、接著要讀畫面時才會等，而且有上限（PAGE_SETTLE_S＋PAGE_LOAD_MAX_S 或 PAGE_FIXED_WAIT_S）
    still_loading = capture.loading_probe(ctx.last_browser)
    if still_loading is not None:
        if PAGE_SETTLE_S - elapsed > 0:
            # ast-grep-ignore: no-sleep-in-router
            time.sleep(PAGE_SETTLE_S - elapsed)
        deadline = time.monotonic() + PAGE_LOAD_MAX_S
        while time.monotonic() < deadline:
            if not still_loading():
                break
            # ast-grep-ignore: no-sleep-in-router
            time.sleep(0.3)
    elif PAGE_FIXED_WAIT_S - elapsed > 0:
        # ast-grep-ignore: no-sleep-in-router
        time.sleep(PAGE_FIXED_WAIT_S - elapsed)
    ctx.page_pending = None


def read_screen(ctx: Optional[ExecContext] = None) -> str:
    """截圖 → 縮到 1280 → 送雲端看圖；結果寫入 ctx.replies。暫存檔一律刪除。沒有雲端（或 CLOUD_VISION_ENABLED 關閉）不截圖，回 ❌。
    語句提到頁面／網頁時只截前景瀏覽器視窗；找不到或截失敗時 macOS 退回整個主螢幕，Windows 回 ❌、什麼都不送。結果會註明截的是什麼"""
    ctx = ctx or ExecContext()
    if not (config.CLOUD_VISION_ENABLED and cloud_client.available()):
        return "❌ 沒有雲端 AI，看不了畫面"
    step = ctx.step if ctx.step is not None else {}
    t = time.perf_counter()
    _wait_for_page(ctx)
    step["wait_ms"] = (time.perf_counter() - t) * 1000
    window = None
    if _PAGE_WORDS_RE.search(ctx.utterance):
        scope = "page"
    else:
        scope = "screen" if not ctx.utterance or _SCREEN_WORDS_RE.search(ctx.utterance) else ""
    if scope != "screen":
        t = time.perf_counter()
        window, why = capture.pick(scope, ctx.last_browser)
        step["window_ms"] = (time.perf_counter() - t) * 1000
        if why:
            return f"❌ {why}，沒有截圖"

    tmp = Path(tempfile.mkdtemp(prefix="macvoice_"))
    try:
        raw, small = tmp / "screen.png", tmp / "screen_small.png"
        t = time.perf_counter()
        ok, err, window = capture.take(window, raw)
        target = "整個螢幕" if window is None else f"{app_label(window.app)}視窗" + (f"「{window.title}」" if window.title else "")
        step["capture_ms"] = (time.perf_counter() - t) * 1000
        step["capture_target"] = target
        if not ok:
            return f"❌ 截圖失敗（{err}）"
        t = time.perf_counter()
        ok, err = capture.shrink(raw, small, SCREEN_MAX_PX)
        step["resize_ms"] = (time.perf_counter() - t) * 1000
        if not ok:
            return f"❌ 縮圖失敗（{err}）"
        return _describe(ctx, step, small, tmp, target)
    except OSError as e:
        return f"❌ 讀取截圖失敗（{e}）"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _describe(ctx: ExecContext, step: dict, small: Path, tmp: Path, target: str) -> str:
    """縮好的圖轉 JPEG 送雲端，問題用使用者原句；太大、雲端失敗、沒有文字都回 ❌。只記大小與耗時，不記圖片"""
    jpg = tmp / "screen.jpg"
    for quality in (80, 60):
        size = jpg.stat().st_size if capture.to_jpeg(small, jpg, quality) else 0
        step["image"] = {"bytes": size, "quality": quality}
        if 0 < size <= CLOUD_IMAGE_MAX_BYTES:
            break
    else:
        return "❌ 截圖太大或轉檔失敗，沒有送出"
    meta: dict = {}
    messages = [
        {"role": "system", "content": cloud_client.vision_prompt()},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpg.read_bytes()).decode()}},
            {"type": "text", "text": ctx.utterance or SCREEN_QUESTION},
        ]},
    ]
    try:
        message = cloud_client.chat(messages, meta=meta)
    except cloud_client.CloudError as e:
        return f"❌ 雲端無法辨識畫面（{e}）"
    finally:
        step["vision_cloud"] = meta
    text = message.get("content") or ""
    if not text:
        return "❌ 畫面辨識沒有輸出內容"
    ctx.replies.append(text)
    return f"✅ 畫面內容（{target}）：{text}"
