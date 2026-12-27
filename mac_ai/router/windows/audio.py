"""系統音量（osapi.audio 的 Windows 實作）：Core Audio 的 IAudioEndpointVolume，控制預設輸出裝置。設定後讀回確認。"""
import contextlib
import ctypes
import functools
from ctypes import wintypes
from typing import Optional, Tuple

from mac_ai.router.windows import front

_NO_DEVICE = -2147023728  # 0x80070490 ERROR_NOT_FOUND：沒有輸出裝置


@functools.lru_cache(maxsize=None)
def _interfaces():
    """COM 介面定義（函式的順序就是 vtable 的順序，用不到的也要列）→ (建立列舉器的函式, IAudioEndpointVolume)"""
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    from comtypes.client import CreateObject
    P, F, U, B = ctypes.POINTER, ctypes.c_float, ctypes.c_uint, wintypes.BOOL
    guid, unknown = (["in"], P(GUID), "ctx"), (["in"], P(IUnknown), "p")

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", unknown),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", unknown),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], P(U), "n")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], F, "db"), guid),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], F, "level"), guid),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], P(F), "db")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], P(F), "level")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], U, "ch"), (["in"], F, "db"), guid),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], U, "ch"), (["in"], F, "level"), guid),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], U, "ch"), (["out"], P(F), "db")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], U, "ch"), (["out"], P(F), "level")),
            COMMETHOD([], HRESULT, "SetMute", (["in"], B, "mute"), guid),
            COMMETHOD([], HRESULT, "GetMute", (["out"], P(B), "mute")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], P(GUID), "iid"), (["in"], wintypes.DWORD, "context"),
                               (["in"], ctypes.c_void_p, "params"), (["out"], P(P(IUnknown)), "out"))]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], U, "flow"), (["in"], wintypes.DWORD, "mask"), (["out"], P(P(IUnknown)), "out")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], U, "flow"), (["in"], U, "role"), (["out"], P(P(IMMDevice)), "out")),
        ]
    return lambda: CreateObject(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=IMMDeviceEnumerator), IAudioEndpointVolume


@contextlib.contextmanager
def _endpoint():
    """預設輸出裝置的音量介面；只在這個區塊、這個執行緒內使用"""
    with front.com():
        create, volume = _interfaces()
        device = create().GetDefaultAudioEndpoint(0, 1)  # eRender、eMultimedia
        control = device.Activate(volume._iid_, 23, None).QueryInterface(volume)
        try:
            yield control
        finally:
            del control, device


def _reason(e: Exception) -> str:
    if isinstance(e, front.COMError):
        return "沒有音訊輸出裝置" if e.args[0] == _NO_DEVICE else f"系統錯誤 {e.args[0] & 0xFFFFFFFF:#x}"
    return str(e)[:120]


def _read(control) -> Tuple[int, bool]:
    return round(control.GetMasterVolumeLevelScalar() * 100), bool(control.GetMute())


def read_volume() -> Tuple[Optional[int], bool, str]:
    try:
        with _endpoint() as control:
            level, muted = _read(control)
            return level, muted, ""
    except (OSError, ImportError, front.COMError) as e:
        return None, False, f"讀取音量失敗（{_reason(e)}）"


def set_volume(level: Optional[int], mute: Optional[bool]) -> Tuple[bool, str]:
    try:
        with _endpoint() as control:
            if level is not None:
                control.SetMasterVolumeLevelScalar(level / 100, None)
            if mute is not None:
                control.SetMute(mute, None)
            now, muted = _read(control)
    except (OSError, ImportError, front.COMError) as e:
        return False, _reason(e)
    if (level is not None and abs(now - level) > 1) or (mute is not None and muted != mute):
        return False, f"設定後讀回的是 {now}%{'、靜音' if muted else ''}"
    return True, ""
