"""Windows 的音量、亮度、深色模式、睡眠、鎖定、防止睡眠（假的系統 API，兩個平台都能跑）"""
import contextlib
import types

import pytest

from mac_ai.router.exec import system_tools
from mac_ai.router.pipeline import process_voice_command
from mac_ai.router.windows import audio, display, front, power

pytestmark = pytest.mark.usefixtures("windows")


# ---------- 音量 ----------
class Speaker:
    def __init__(self, level=0.5, muted=0, frozen=False):
        self.level, self.muted, self.frozen = level, muted, frozen

    def GetMasterVolumeLevelScalar(self):
        return self.level

    def GetMute(self):
        return self.muted

    def SetMasterVolumeLevelScalar(self, level, _):
        self.level = self.level if self.frozen else level

    def SetMute(self, mute, _):
        self.muted = self.muted if self.frozen else int(mute)


@pytest.fixture
def speaker(monkeypatch):
    s = Speaker()
    monkeypatch.setattr(audio, "_endpoint", lambda: contextlib.nullcontext(s))
    return s


@pytest.mark.parametrize("level", [0, 50, 100])
def test_set_volume_is_read_back(speaker, level):
    assert system_tools.set_system_volume(level=level) == f"✅ 音量設為 {level}%" and round(speaker.level * 100) == level


def test_mute_and_step_share_the_cross_platform_rules(speaker):
    assert system_tools.set_system_volume(mute=True) == "✅ 已靜音" and speaker.muted
    assert system_tools.volume_step("up") == "✅ 音量調大到 60%，已取消靜音" and not speaker.muted


def test_volume_that_did_not_change_is_a_failure(speaker):
    speaker.frozen = True
    assert system_tools.set_system_volume(level=80).startswith("❌") and system_tools.set_system_volume(mute=True).startswith("❌")


def test_no_output_device_is_reported(monkeypatch):
    def gone():
        raise front.COMError(-2147023728, "找不到元素", None)
    monkeypatch.setattr(audio, "_endpoint", gone)
    assert "沒有音訊輸出裝置" in system_tools.volume_step("up") and "沒有音訊輸出裝置" in system_tools.set_system_volume(level=10)


# ---------- 亮度 ----------
class Monitors:
    """levels：螢幕 → [最小, 目前, 最大] 或 None（不支援 DDC/CI）"""

    def __init__(self, levels, frozen=()):
        self.levels, self.frozen, self.destroyed = levels, frozen, 0

    def EnumDisplayMonitors(self, dc, clip, visit, _):
        for i in range(len(self.levels)):
            visit(i + 1, None, None, 0)

    def GetNumberOfPhysicalMonitorsFromHMONITOR(self, monitor, ref):
        ref._obj.value = 1
        return 1

    def GetPhysicalMonitorsFromHMONITOR(self, monitor, count, array):
        array[0].handle = monitor
        return 1

    def DestroyPhysicalMonitors(self, count, array):
        self.destroyed += 1

    def GetMonitorBrightness(self, handle, low, now, high):
        level = self.levels[handle - 1]
        if level is None:
            return 0
        low._obj.value, now._obj.value, high._obj.value = level
        return 1

    def SetMonitorBrightness(self, handle, value):
        if handle not in self.frozen:
            self.levels[handle - 1][1] = value
        return 1


@pytest.fixture
def monitors(monkeypatch):
    def setup(levels, builtin=(), **kw):
        m = Monitors(levels, **kw)
        monkeypatch.setattr(display, "_user32", lambda: m)
        monkeypatch.setattr(display, "_dxva2", lambda: m)
        monkeypatch.setattr(display, "_builtin", lambda direction, steps: list(builtin))
        monkeypatch.setattr(display, "_READBACK_WAIT_S", 0.0)
        return m
    return setup


@pytest.mark.parametrize("direction, steps, after", [("up", 4, 75), ("down", 4, 25), ("up", 16, 100), ("down", 16, 0)])
def test_brightness_step_is_one_sixteenth_of_the_range(monitors, direction, steps, after):
    m = monitors([[0, 50, 100], [0, 50, 100]])
    assert system_tools.adjust_screen_brightness(direction, steps).startswith("✅")
    assert [level[1] for level in m.levels] == [after, after] and m.destroyed == 2


def test_partially_and_fully_unsupported_monitors_are_reported(monitors):
    monitors([[0, 50, 100], None])
    assert system_tools.adjust_screen_brightness("up") == "✅ 已將螢幕調亮 3 格（2 台螢幕有 1 台不支援）"
    monitors([None, None])
    assert system_tools.adjust_screen_brightness("up") == "❌ 調整亮度失敗（螢幕不支援從電腦調整亮度）"


def test_brightness_that_did_not_change_is_a_failure(monitors):
    monitors([[0, 50, 100]], frozen=(1,))
    assert system_tools.adjust_screen_brightness("up").startswith("❌")


def test_laptop_panel_is_not_counted_twice(monitors):
    monitors([None], builtin=[True])
    assert system_tools.adjust_screen_brightness("up") == "✅ 已將螢幕調亮 3 格"


# ---------- 深色模式 ----------
@pytest.fixture
def theme(monkeypatch):
    values, sent = {"AppsUseLightTheme": 1, "SystemUsesLightTheme": 1}, []

    def write(key, name, reserved, kind, value):
        values[name] = value
    reg = types.SimpleNamespace(HKEY_CURRENT_USER=0, KEY_READ=1, KEY_SET_VALUE=2, REG_DWORD=4, OpenKey=lambda *a: contextlib.nullcontext(0),
                                QueryValueEx=lambda key, name: (values[name], 4), SetValueEx=write)
    monkeypatch.setitem(front.sys.modules, "winreg", reg)
    monkeypatch.setattr(display, "_user32", lambda: types.SimpleNamespace(SendMessageTimeoutW=lambda *a: sent.append(a[3])))
    return types.SimpleNamespace(values=values, sent=sent, reg=reg)


def test_dark_mode_sets_apps_and_system_and_notifies(theme):
    assert system_tools.system_power_action("dark_mode_on") == "✅ 已開啟深色模式"
    assert set(theme.values.values()) == {0} and theme.sent == ["ImmersiveColorSet"]
    assert system_tools.system_power_action("toggle_dark_mode").startswith("✅") and set(theme.values.values()) == {1}
    system_tools.system_power_action("toggle_dark_mode")
    assert set(theme.values.values()) == {0}
    system_tools.system_power_action("dark_mode_off")
    assert set(theme.values.values()) == {1}


def test_dark_mode_failure_is_reported(theme):
    theme.reg.SetValueEx = lambda *a: None
    assert system_tools.system_power_action("dark_mode_on").startswith("❌")


# ---------- 睡眠、鎖定 ----------
def _dll(monkeypatch, **funcs):
    monkeypatch.setattr(power.ctypes, "WinDLL", lambda name, **kw: types.SimpleNamespace(**funcs), raising=False)
    monkeypatch.setattr(power.ctypes, "get_last_error", lambda: 1, raising=False)


def test_lock_only_claims_the_request_was_sent(monkeypatch):
    _dll(monkeypatch, LockWorkStation=lambda: 1)
    assert system_tools.system_power_action("lock_screen") == "✅ 已鎖定螢幕（已送出鎖定要求）"
    _dll(monkeypatch, LockWorkStation=lambda: 0)
    assert system_tools.system_power_action("lock_screen").startswith("❌")


def test_sleep_asks_for_sleep_not_hibernate_and_needs_the_privilege(monkeypatch):
    calls = []
    _dll(monkeypatch, SetSuspendState=lambda *a: calls.append(a) or 1)
    monkeypatch.setattr(power, "_enable_shutdown_privilege", lambda: True)
    assert system_tools.system_power_action("sleep") == "✅ 系統進入睡眠" and calls == [(False, False, False)]
    monkeypatch.setattr(power, "_enable_shutdown_privilege", lambda: False)
    assert system_tools.system_power_action("sleep").startswith("❌") and len(calls) == 1


# ---------- 防止睡眠 ----------
@pytest.fixture
def states(monkeypatch):
    log = []
    monkeypatch.setattr(power, "_awake", None)
    monkeypatch.setattr(power, "_kernel32", lambda: types.SimpleNamespace(
        SetThreadExecutionState=lambda flags: log.append((flags, power.threading.current_thread().name)) or 1))
    yield log
    power.stop_awake()


def test_awake_request_is_held_and_released_by_its_own_thread(states):
    assert system_tools.keep_awake(1).startswith("✅ 電腦會保持清醒到") and states == [(0x80000003, "keep-awake")]
    assert system_tools.keep_awake(0) == "✅ 電腦恢復自動睡眠" and states[1:] == [(0x80000000, "keep-awake")]
    assert system_tools.keep_awake(0) == "⏭️ 本來就沒有在防止睡眠"


def test_awake_expires_by_itself(states):
    assert power.start_awake(0) == (True, "")
    power._awake._thread.join(2)
    assert [flags for flags, _ in states] == [0x80000003, 0x80000000] and power.stop_awake() is False


def test_refused_awake_request_is_a_failure(monkeypatch, states):
    monkeypatch.setattr(power, "_kernel32", lambda: types.SimpleNamespace(SetThreadExecutionState=lambda flags: 0))
    assert system_tools.keep_awake(1).startswith("❌") and power._awake is None


# ---------- 黑箱：一句話 → 路由 → 工具 → Windows 實作（只有系統 API 是假的） ----------
def say(text):
    logs = [log for step in process_voice_command(text)["steps"] for log in step["logs"]]
    assert len(logs) == 1 and logs[0].startswith("✅"), logs


def test_spoken_volume(speaker):
    for level in (0, 50, 100):
        say(f"音量調到{level}")
        assert round(speaker.level * 100) == level
    say("靜音")
    assert speaker.muted
    say("取消靜音")
    assert not speaker.muted


def test_spoken_brightness_changes_every_monitor(monitors):
    m = monitors([[0, 50, 100], [0, 20, 100]])
    say("螢幕調亮一點")
    assert [level[1] for level in m.levels] == [69, 39]
    say("螢幕調暗一點")
    assert [level[1] for level in m.levels] == [50, 20]


def test_spoken_dark_mode(theme):
    say("打開深色模式")
    assert set(theme.values.values()) == {0}
    say("關閉深色模式")
    assert set(theme.values.values()) == {1}


def test_spoken_keep_awake_lock_and_sleep(states, monkeypatch):
    say("電腦保持清醒一分鐘")
    say("電腦可以睡了")
    assert [flags for flags, _ in states] == [0x80000003, 0x80000000]
    calls = []
    _dll(monkeypatch, LockWorkStation=lambda: calls.append("lock") or 1, SetSuspendState=lambda *a: calls.append("sleep") or 1)
    monkeypatch.setattr(power, "_enable_shutdown_privilege", lambda: True)
    say("鎖定螢幕")
    say("讓電腦睡眠")
    assert calls == ["lock", "sleep"]
