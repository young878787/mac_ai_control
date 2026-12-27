"""語音助手啟動入口：啟動 STT 服務，收音 → 喚醒詞 → 執行指令。

    python main.py                  啟動全部服務並開始收音（Ctrl+C 結束）
    python main.py --no-stt         不啟動 STT、不收音（只看設定與雲端狀態）
    python main.py --text "打開小算盤"  直接送入文字指令後結束（不啟動任何服務、不檢查喚醒詞）
    python main.py --ui             同時顯示桌面角色（Electron）；此模式預設啟用喚醒詞
    python main.py --ui --character hiyori   換一個桌面角色（預設 rushia）
    python main.py --stt-engine xasr   語音辨識改用備用引擎 X-ASR（預設：macOS 用 macos-stt，Windows 用 xasr）
"""
import argparse
import secrets
import signal
import sys
import threading
from typing import List, Optional

import build_vocab
from mac_ai import config
from mac_ai.assistant import MusicMaintenance, run_voice_loop
from mac_ai.router import LEXICON, process_choice, process_voice_command, task_runner
from mac_ai.router.chat import emotion_va
from mac_ai.router.state import music_prefs, prefs_db
from mac_ai.router.intent import catalog
from mac_ai.router.llm import cloud_client
from mac_ai.router.text import pinyin
from mac_ai.router.web import youtube_client
from mac_ai.services import ServiceError, check_ui_ready, stop_all, stt_service, ui_service, xasr_stt_service
from mac_ai.stt.mic import MicSource
from mac_ai.ui_bus import UiBus
from mac_ai.wake import WakeGate

MUSIC_DB_WAIT_S = 30.0  # --text 一次性模式等資料庫準備好的上限（冷啟動 import alembic 實測最久約 5 秒）
TEXT_DRAIN_S = 120.0  # --text 一次性模式等背景任務做完的上限；逾時就取消（task_runner.stop）


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Mac 語音助手：說喚醒詞加上指令即可控制電腦")
    p.add_argument("--text", nargs="+", metavar="文字",
                   help="直接送入文字指令後結束（不啟動任何服務、不檢查喚醒詞）")
    p.add_argument("--no-stt", action="store_true", help="不啟動 STT、不收音（只看設定與雲端狀態）")
    p.add_argument("--stt-engine", choices=["macos", "xasr"], default=None,
                   help=f"語音辨識引擎（預設 {config.STT_ENGINE}）：macos＝macos-stt（只能在 macOS）；xasr＝X-ASR（sherpa-onnx，比較不準的備用引擎）")
    p.add_argument("--device", type=int, default=None, help="麥克風輸入裝置編號（預設系統預設麥克風）")
    p.add_argument("--ui", action="store_true", help="顯示桌面角色（Electron）；此模式預設啟用喚醒詞")
    p.add_argument("--character", choices=list(config.UI_CHARACTERS), default=None,
                   help="桌面角色（搭配 --ui；預設 rushia）")
    return p.parse_args(argv)


def report(icon: str, error: ServiceError, note: str = "") -> None:
    """第一行放摘要與提示；服務 log 的尾巴（若有）接在後面"""
    head, _, detail = str(error).partition("\n")
    print(f"{icon} {head}{note}")
    if detail:
        print(detail)


def wait_forever() -> None:
    while not threading.Event().wait(1.0):  # Windows 上沒有逾時的 wait 收不到 Ctrl+C
        pass


def watch_ui(ui, stop: threading.Event) -> None:
    """桌面角色意外結束時警告一次；語音助手繼續執行，不自動重啟 UI"""
    while not stop.wait(1.0):
        if not ui.alive() and not stop.is_set():
            print("\n⚠️ 桌面角色介面已結束，語音助手繼續執行（Ctrl+C 結束）")
            return


def announce_music_db(music_db) -> None:
    """偏好資料庫在背景準備好之後，把 ensure_schema 的 ⚠️ 提示（升級失敗、損毀改名）印給使用者看（不阻塞啟動）"""
    music_db.wait_ready()
    if music_db.message:
        print(music_db.message)


def task_events(bus: Optional[UiBus]):
    """背景任務的事件：旁白印出來；有桌面角色時 task／narration 事件都送 UI"""
    def emit(event: dict) -> None:
        if event.get("type") == "narration":
            print(f"💬 {event['text']}")
        if bus is not None:
            bus.publish(event)
    return emit


def music_maintenance(music_db) -> MusicMaintenance:
    """點歌定時整理（啟動時一次、之後每 config.MUSIC_MAINT_INTERVAL_S）；由 run_voice_loop 排進指令佇列"""
    return MusicMaintenance(music_db, maintain=music_prefs.maintain, fetch_versions=youtube_client.fetch_client_versions,
                            store_versions=music_prefs.store_client_versions, schedule=music_prefs.MaintenanceSchedule())


def run(args: argparse.Namespace) -> int:
    """啟動服務並進入主迴圈，直到 Ctrl+C（KeyboardInterrupt）。回傳結束碼；服務一律在離開前收掉"""
    model = config.UI_CHARACTERS[args.character] if args.character else config.UI_MODEL_PATH
    if args.ui:
        problem = check_ui_ready(model)
        if problem:
            print(f"❌ {problem}")
            return 1
    engine = args.stt_engine or config.STT_ENGINE
    if not args.no_stt and engine == "macos" and sys.platform != "darwin":
        print("❌ macos-stt 只能在 macOS 使用，請改用 --stt-engine xasr")
        return 1
    build_vocab.build()  # 確保 STT 詞表與 lexicon.json 同步
    started = []
    mic = None
    bus = None
    stop = threading.Event()
    try:
        print("🚀 啟動服務中…")
        stt = None
        if not args.no_stt:
            try:
                stt = xasr_stt_service() if engine == "xasr" else stt_service()
                started.append(stt)
                stt.start()
            except ServiceError as e:
                report("❌", e)
                return 1
            try:
                stt.wait_ready(config.STT_START_TIMEOUT_S)
                print("✅ STT 就緒")
            except ServiceError as e:
                report("❌", e)
                return 1
        print(cloud_client.status_line())

        if stt is None:
            print("（--no-stt）沒有收音，Ctrl+C 結束")
            wait_forever()
            return 0

        music_db = prefs_db.MUSIC_DB  # 執行時才取（測試會換成暫存目錄）
        music_db.start()  # 背景準備 schema（不阻塞）；準備好之前點歌照常播放、只是不寫紀錄
        threading.Thread(target=announce_music_db, args=(music_db,), daemon=True).start()
        threading.Thread(target=pinyin.warm, daemon=True).start()  # 先付掉第一次開 ICU 的 42 ms
        threading.Thread(target=emotion_va.warmup, daemon=True).start()  # 情緒模型首次載入不讓第一句 Chat 付
        voice_args = {"maintenance": music_maintenance(music_db)}
        if args.ui:
            bus = UiBus(token=secrets.token_urlsafe(32))
            try:
                bus.start()
            except OSError as e:
                print(f"❌ {e}")
                return 1
            ui = ui_service(bus.url, bus.health_url, model)
            started.append(ui)
            try:
                ui.start()
                ui.wait_ready(config.UI_START_TIMEOUT_S)
                print("✅ 桌面角色就緒")
                threading.Thread(target=watch_ui, args=(ui, stop), daemon=True).start()
            except ServiceError as e:
                report("⚠️", e, "（沒有桌面角色，語音仍可使用）")
            voice_args.update(gate=WakeGate(enabled=True), bus=bus)

        catalog.DEFAULT.installed()  # 先掃描已安裝 App（約 50 ms），第一句話的比對才不用等
        mic = MicSource(args.device)
        try:
            mic.start()
        except OSError as e:
            hint = "請到 設定 → 隱私權 → 麥克風，允許傳統型應用程式使用麥克風" if config.WINDOWS else "請確認終端機已授權麥克風"
            print(f"❌ {e}（{hint}）")
            return 1
        if config.WAKE_WORD_ENABLED or args.ui:
            names = "、".join(LEXICON["wake_words"]["names"])
            print(f"🎤 開始收音：說「{names}」加上指令，Ctrl+C 結束")
        else:
            print("🎤 開始收音：喚醒詞已關閉，直接說出指令，Ctrl+C 結束")
        hints = config.STT_HINTS_PATH.read_text(encoding="utf-8").splitlines()
        show_partial = (lambda t: print(f"\r\033[K👂 {t}", end="", flush=True)) if sys.stdout.isatty() else None
        task_runner.start(task_events(bus))
        run_voice_loop(mic, process_voice_command, stop, hints=hints, show_partial=show_partial, choose=process_choice, **voice_args)
        return 0
    finally:
        stop.set()
        if mic is not None:
            mic.close()
        print("\n🛑 關閉服務中…")
        task_runner.stop()
        stop_all(started)
        if bus is not None:
            bus.stop()


def enable_ansi() -> None:
    """Windows 10 的主控台預設把清除整行、灰字的控制碼直接印出來，要自己打開；輸出不是主控台時不做事"""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    handle, mode = ctypes.c_void_p(kernel32.GetStdHandle(-11)), ctypes.c_ulong()  # -11＝STD_OUTPUT_HANDLE
    if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel32.SetConsoleMode(handle, mode.value | 4)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.text:
        music_db = prefs_db.MUSIC_DB  # 一次性模式：同步準備好資料庫再執行，點歌的事件才寫得進去（約增加 alembic 的載入時間）
        music_db.start()
        music_db.wait_ready(MUSIC_DB_WAIT_S)
        if music_db.message:
            print(music_db.message)
        runner = task_runner.start(task_events(None))
        try:
            process_voice_command(" ".join(args.text))
            if not runner.drain(TEXT_DRAIN_S):
                print(f"⚠️ 背景任務 {TEXT_DRAIN_S:.0f} 秒內沒做完，取消")
        finally:
            task_runner.stop()
        return 0
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)  # kill 也走 KeyboardInterrupt 的收尾流程
    if hasattr(signal, "SIGBREAK"):  # Windows 的 Ctrl+Break 也走同一套收尾
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    try:
        return run(args)
    except KeyboardInterrupt:  # Ctrl+C：服務已在 run() 的 finally 收掉
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    if sys.platform == "win32":  # 輸出導到檔案或管線時 Windows 預設 cp950，印 emoji 會直接出錯
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8", errors="replace")
        enable_ansi()
    sys.exit(main())
