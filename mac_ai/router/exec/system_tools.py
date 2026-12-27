"""系統與 App 工具：開關 App、音量、亮度、深色模式／睡眠／鎖定、開專案。LLM 看得到（TOOLS_SCHEMA）；
volume_step、keep_awake 例外：本機工具（local_actions 登錄），只有 Fast Path 呼叫。實際操作在 osapi。"""
import os
from datetime import datetime, timedelta
from typing import Optional

from mac_ai.config import KEEP_AWAKE_MAX_MINUTES, VOLUME_STEP
from mac_ai.router.osapi import apps, audio, display, power
from mac_ai.router.text.lexicon import MAC_APP_ALIASES, app_label, project_index, resolve_project


def _note(detail: str) -> str:
    return f"（{detail}）" if detail else ""


def control_mac_app(app_name: str, action: str = "open") -> str:
    """開關應用程式"""
    normalized_key = app_name.strip().lower()
    target_app = MAC_APP_ALIASES.get(normalized_key, app_name)
    label = app_label(target_app)

    if action == "open":
        ok, detail = apps.open_app(target_app)
        return f"✅ 已開啟應用程式：{label}{_note(detail)}" if ok else f"❌ 開啟失敗：{label}（{detail}）"
    elif action == "quit":
        ok, detail = apps.quit_app(target_app)
        return f"✅ 已關閉應用程式：{label}{_note(detail)}" if ok else f"❌ 關閉失敗：{label}（{detail}）"
    return f"⚠️ 未知的動作：{action}"


def set_system_volume(level: Optional[int] = None, mute: Optional[bool] = None) -> str:
    """設定系統音量與靜音"""
    results = []
    if level is not None:
        clamped_level = max(0, min(100, int(level)))
        ok, err = audio.set_volume(clamped_level, None)
        if not ok:
            return f"❌ 設定音量失敗（{err}）"
        results.append(f"音量設為 {clamped_level}%")
    if mute is not None:
        ok, err = audio.set_volume(None, mute)
        if not ok:
            return f"❌ 設定靜音失敗（{err}）"
        results.append("已靜音" if mute else "已取消靜音")
    return "✅ " + "、".join(results)


def volume_step(direction: str, ctx=None) -> str:
    """相對調整系統音量（『大聲一點』『小聲一點』）：讀目前音量，加減 VOLUME_STEP，夾在 0～100 後設定。
    靜音時調大聲會解除靜音，調小聲維持靜音。輸出裝置沒有系統音量 → ❌。
    本機工具：不在 TOOLS_SCHEMA，LLM 叫不到；ctx 只是為了符合本機工具的呼叫方式"""
    if direction not in ("up", "down"):
        return f"⚠️ 未知的方向：{direction}"
    current, muted, err = audio.read_volume()
    if current is None:
        return f"❌ {err}"
    target = max(0, min(100, current + (VOLUME_STEP if direction == "up" else -VOLUME_STEP)))
    unmute = direction == "up" and muted
    ok, err = audio.set_volume(target, False if unmute else None)
    if not ok:
        return f"❌ 調整音量失敗（{err}）"
    edge = target == current and (target == 100 if direction == "up" else target == 0)
    text = f"音量已經是{'最大' if direction == 'up' else '最小'}（{target}%）" if edge else f"音量{'調大' if direction == 'up' else '調小'}到 {target}%"
    return f"✅ {text}" + ("，已取消靜音" if unmute else "")


def adjust_screen_brightness(direction: str, steps: int = 3) -> str:
    """調整螢幕亮度，一格是全範圍的 1/16"""
    steps = max(1, min(16, int(steps)))
    ok, detail = display.change_brightness(direction, steps)
    action_text = "調亮" if direction == "up" else "調暗"
    return f"✅ 已將螢幕{action_text} {steps} 格{_note(detail)}" if ok else f"❌ 調整亮度失敗（{detail}）"


def system_power_action(action: str) -> str:
    """控制深色模式、睡眠或鎖定螢幕"""
    if action == "toggle_dark_mode":
        ok, detail = display.set_dark_mode(None)
        return f"✅ 已切換深色/淺色模式{_note(detail)}" if ok else f"❌ 切換深色模式失敗（{detail}）"
    elif action in ("dark_mode_on", "dark_mode_off"):
        on = action == "dark_mode_on"
        ok, detail = display.set_dark_mode(on)
        if not ok:
            return f"❌ 設定深色模式失敗（{detail}）"
        return ("✅ 已開啟深色模式" if on else "✅ 已關閉深色模式（淺色）") + _note(detail)
    elif action == "sleep":
        ok, detail = power.sleep()
        return f"✅ 系統進入睡眠{_note(detail)}" if ok else f"❌ 睡眠失敗（{detail}）"
    elif action == "lock_screen":
        ok, detail = power.lock()
        return f"✅ 已鎖定螢幕{_note(detail)}" if ok else f"❌ 鎖定螢幕失敗（{detail}）"
    return f"⚠️ 不支援的系統動作：{action}"


def open_project(project_name: str, editor: Optional[str] = None) -> str:
    """用編輯器開啟白名單內的專案資料夾（不接受任意路徑）；editor 預設 Visual Studio Code"""
    hit = resolve_project(project_name)
    if hit is None:
        known = "、".join(sorted({name for name, _ in project_index().values()})[:10]) or "（無）"
        return f"❌ 找不到專案：{project_name}（已知專案：{known}）"
    (name, path), _, _ = hit
    if not os.path.isdir(path):
        return f"❌ 專案路徑不存在：{path}"
    target = editor or "Visual Studio Code"
    ok, err = apps.open_with(target, path)
    return f"✅ 已用 {target} 開啟專案：{name}" if ok else f"❌ 開啟專案失敗：{name}（{err}）"


# ---- 防止睡眠（計畫 docs/plans/active/2026-12-11-v1-live-fixes.md §2.5）----
def _duration_text(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return "".join([f"{h} 小時" if h else "", " " if h and m else "", f"{m} 分鐘" if m else ""])


def keep_awake(minutes: int, ctx=None) -> str:
    """讓電腦保持清醒 minutes 分鐘（0＝提前結束、恢復自動睡眠）；再說一次就先結束舊的再重新計時，上限 KEEP_AWAKE_MAX_MINUTES。
    本機工具：不在 TOOLS_SCHEMA，LLM 叫不到；ctx 只是為了符合本機工具的呼叫方式"""
    was = power.stop_awake()
    if minutes <= 0:
        return "✅ 電腦恢復自動睡眠" if was else "⏭️ 本來就沒有在防止睡眠"
    capped = minutes > KEEP_AWAKE_MAX_MINUTES
    minutes = min(minutes, KEEP_AWAKE_MAX_MINUTES)
    ok, err = power.start_awake(minutes * 60)
    if not ok:
        return f"❌ 防止睡眠失敗（{err}）"
    until = (datetime.now() + timedelta(minutes=minutes)).strftime("%H:%M")
    note = f"，最長只能 {_duration_text(KEEP_AWAKE_MAX_MINUTES)}" if capped else ""
    return f"✅ 電腦會保持清醒到 {until}（{_duration_text(minutes)}{note}）"
