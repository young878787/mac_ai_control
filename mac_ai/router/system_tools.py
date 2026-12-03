"""系統與 App 工具：開關 App、音量、亮度、深色模式／睡眠／鎖定、開專案。LLM 看得到（TOOLS_SCHEMA）；
volume_step 例外：本機工具（local_actions 登錄），只有 Fast Path 呼叫。"""
import os
import re
from typing import Optional

from mac_ai.config import VOLUME_STEP
from mac_ai.router.exec_context import EXTERNAL_TIMEOUT_S
from mac_ai.router.lexicon import MAC_APP_ALIASES, project_index, resolve_project
from mac_ai.router.proc import _run


def control_mac_app(app_name: str, action: str = "open") -> str:
    """透過 open -a 或 osascript 開關 macOS 應用程式"""
    normalized_key = app_name.strip().lower()
    target_app = MAC_APP_ALIASES.get(normalized_key, app_name)

    if action == "open":
        ok, err = _run(["open", "-a", target_app], EXTERNAL_TIMEOUT_S)
        return f"✅ 已開啟應用程式：{target_app}" if ok else f"❌ 開啟失敗：{target_app}（{err}）"
    elif action == "quit":
        script = f'tell application "{target_app}" to quit'
        ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
        return f"✅ 已關閉應用程式：{target_app}" if ok else f"❌ 關閉失敗：{target_app}（{err}）"
    return f"⚠️ 未知的動作：{action}"


def set_system_volume(level: Optional[int] = None, mute: Optional[bool] = None) -> str:
    """透過 AppleScript 控制 macOS 系統音量"""
    results = []
    if level is not None:
        clamped_level = max(0, min(100, int(level)))
        ok, err = _run(["osascript", "-e", f"set volume output volume {clamped_level}"], EXTERNAL_TIMEOUT_S)
        if not ok:
            return f"❌ 設定音量失敗（{err}）"
        results.append(f"音量設為 {clamped_level}%")
    if mute is not None:
        mute_str = "true" if mute else "false"
        ok, err = _run(["osascript", "-e", f"set volume output muted {mute_str}"], EXTERNAL_TIMEOUT_S)
        if not ok:
            return f"❌ 設定靜音失敗（{err}）"
        results.append("已靜音" if mute else "已取消靜音")
    return "✅ " + "、".join(results)


_VOLUME_SETTINGS_RE = re.compile(r"output volume:(\d+)\b.*output muted:(true|false)")


def volume_step(direction: str, ctx=None) -> str:
    """相對調整系統音量（『大聲一點』『小聲一點』）：讀目前音量，加減 VOLUME_STEP，夾在 0～100 後設定。
    靜音時調大聲會解除靜音，調小聲維持靜音。輸出裝置沒有系統音量（HDMI、部分藍牙）讀到 missing value → ❌。
    本機工具：不在 TOOLS_SCHEMA，LLM 叫不到；ctx 只是為了符合本機工具的呼叫方式"""
    if direction not in ("up", "down"):
        return f"⚠️ 未知的方向：{direction}"
    ok, out = _run(["osascript", "-e", "get volume settings"], EXTERNAL_TIMEOUT_S)
    if not ok:
        return f"❌ 讀取音量失敗（{out}）"
    m = _VOLUME_SETTINGS_RE.search(out)
    if m is None:
        return "❌ 這個輸出裝置沒有系統音量控制，讀不到目前的音量"
    current, muted = int(m[1]), m[2] == "true"
    target = max(0, min(100, current + (VOLUME_STEP if direction == "up" else -VOLUME_STEP)))
    unmute = direction == "up" and muted
    script = f"set volume output volume {target}" + ("\nset volume output muted false" if unmute else "")
    ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
    if not ok:
        return f"❌ 調整音量失敗（{err}）"
    edge = target == current and (target == 100 if direction == "up" else target == 0)
    text = f"音量已經是{'最大' if direction == 'up' else '最小'}（{target}%）" if edge else f"音量{'調大' if direction == 'up' else '調小'}到 {target}%"
    return f"✅ {text}" + ("，已取消靜音" if unmute else "")


def adjust_screen_brightness(direction: str, steps: int = 3) -> str:
    """透過模擬 macOS 亮度鍵 (Key Code 144=調亮, 145=調暗) 調整螢幕亮度"""
    key_code = 144 if direction == "up" else 145
    steps = max(1, min(16, int(steps)))
    script = f'tell application "System Events" to repeat {steps} times\nkey code {key_code}\ndelay 0.05\nend repeat'
    ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
    action_text = "調亮" if direction == "up" else "調暗"
    return f"✅ 已將螢幕{action_text} {steps} 格" if ok else f"❌ 調整亮度失敗（{err}）"


def system_power_action(action: str) -> str:
    """控制深色模式、睡眠或鎖定螢幕"""
    if action == "toggle_dark_mode":
        script = 'tell application "System Events" to tell appearance preferences to set dark mode to not dark mode'
        ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
        return "✅ 已切換深色/淺色模式" if ok else f"❌ 切換深色模式失敗（{err}）"
    elif action in ("dark_mode_on", "dark_mode_off"):
        on = action == "dark_mode_on"
        script = f'tell application "System Events" to tell appearance preferences to set dark mode to {"true" if on else "false"}'
        ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
        if not ok:
            return f"❌ 設定深色模式失敗（{err}）"
        return "✅ 已開啟深色模式" if on else "✅ 已關閉深色模式（淺色）"
    elif action == "sleep":
        ok, err = _run(["pmset", "sleepnow"], EXTERNAL_TIMEOUT_S)
        return "✅ 系統進入睡眠" if ok else f"❌ 睡眠失敗（{err}）"
    elif action == "lock_screen":
        script = 'tell application "System Events" to keystroke "q" using {control down, command down}'
        ok, err = _run(["osascript", "-e", script], EXTERNAL_TIMEOUT_S)
        return "✅ 已鎖定螢幕" if ok else f"❌ 鎖定螢幕失敗（{err}）"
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
    ok, err = _run(["open", "-a", target, path], EXTERNAL_TIMEOUT_S)
    return f"✅ 已用 {target} 開啟專案：{name}" if ok else f"❌ 開啟專案失敗：{name}（{err}）"
