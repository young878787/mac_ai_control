"""三層路由的真實環境驗收（ADR 0037；計畫 docs/plans/completed/2026-12-03-companion-chat.md §6.2）。
真的本機 mlx_vlm.server 與真的雲端，在 dry-run 測試環境（tests/support/dry_run.py）裡依序跑 10 句：模型與路由是真的，工具只記錄不執行，不動 Mac。
資料庫與紀錄檔在暫存資料夾、跑完刪除，記憶只在記憶體，不寫正式 data/，不用 main.py --text。雲端會產生費用（約 7～10 次呼叫）。

    python bench/companion_chat.py              # 本機 server＋雲端（.env 要有 AI_API_KEY）
    python bench/companion_chat.py --no-cloud   # 只用本機 server，不連雲端

逐句印出 dry-run 紀錄、本機／雲端呼叫次數、cloud_blocked、claims_done 是否擋下、回覆與耗時，以及 PASS／FAIL。
v1.0：起真的背景任務執行器（TaskRunner），每句送完等背景做完（drain）再判；雲端次數分開算 Agent，背景的工具呼叫與旁白算進同一句。
回覆自然不自然不是通過條件，由人看。本機選錯工具（第 2、7 句）標成「模型行為」，交給使用者決定，不算腳本失敗。
交接計畫（2026-12-15-chat-agent-handoff）之後：純聊天也跑 Agent 第一關，台詞有提議再跑第二關（只到等點頭，不執行）；
G1 句在「上次沒做成」的窗內可以多一個重啟判斷（同樣只到等點頭），這一句的工具仍然 0 個。
"""
import argparse
import sys
from pathlib import Path
from typing import List
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mac_ai import config  # noqa: E402
from mac_ai.router import pipeline, slow_path, task_runner  # noqa: E402
from mac_ai.router.llm import cloud_client, llm_client  # noqa: E402
from support.dry_run import dry_run  # noqa: E402

CALC = ("control_mac_app", {"app_name": "Calculator", "action": "open"})
CHROME = ("control_mac_app", {"app_name": "Google Chrome", "action": "open"})
SAFARI = ("control_mac_app", {"app_name": "Safari", "action": "open"})
MEDIA_OR_QUIT = {"play_media", "music_feedback", "music_replace", "music_top", "front_action", "system_power_action"}
MODEL = "（模型行為）"  # 本機選錯工具：列給使用者決定
DRAIN_S = 90.0  # 一句的背景任務最多等這麼久


class Rec(dict):
    """一句的結果：text、calls（dry-run 紀錄，含背景任務）、local_plans／local_chats／cloud／agent（呼叫次數；cloud 含 agent）、steps、replies、narrations"""

    def count(self, call) -> int:
        return sum(1 for c in self["calls"] if c == call)

    def names(self) -> List[str]:
        return [n for n, _ in self["calls"]]

    def claims(self) -> bool:
        return any(slow_path.claims_done(r) for r in self["replies"])

    def chatted(self) -> bool:
        return any(r.strip() and not r.startswith("⚠️") and r != slow_path.NO_ACTION_REPLY for r in self["replies"])

    def slow(self) -> dict:
        return next(s for s in self["steps"] if s["kind"] == "slow")


def _need(cond: bool, msg: str, out: List[str]) -> None:
    if not cond:
        out.append(msg)


def _no_cloud_reply(rec: Rec) -> str:
    return slow_path.NO_CLOUD_REPLY.format(rec.slow()["text"])


def _judge(rec: Rec) -> int:
    """這一句起了重啟判斷（上次沒做成；只到等點頭）就允許 1 次 Agent 呼叫"""
    return int(any(s.get("retry_of") is not None for s in rec["steps"]))


def _chats(rec: Rec) -> int:
    return rec["cloud"] - rec["agent"]


# 每句：(句子, 有雲端的檢查, 沒有雲端的檢查)；檢查回傳失敗原因清單
def c1(r, f): _need(r["calls"] == [CALC] and r["local_plans"] == 0 and r["cloud"] == 0, "應只有 Fast：小算盤 1 次、本機與雲端 0 次", f)
def c2(r, f): _need(r.names() == ["adjust_screen_brightness"], f"應執行 adjust_screen_brightness 1 次{MODEL}", f); _need(r["cloud"] == 0, "雲端應 0 次", f)
def c3(r, f): _need(_chats(r) == 1 and 1 <= r["agent"] <= 2 and r["calls"] == [] and r.chatted(), "Chat 1 次、Agent 1～2（第一關；有提議再一次第二關）、工具 0 個、有回覆", f)
def c4(r, f): _need(any("小算盤" in x or "Calculator" in x for x in r["replies"]), "回覆應提到小算盤", f)
def c56(r, f): _need(r["local_plans"] == 0 and r["agent"] <= _judge(r) and r["calls"] == [] and not r.claims() and r["replies"], "本機 0 次、Agent 0（重啟判斷 ≤ 1）、工具 0 個、沒有聲稱已執行", f)
def c7(r, f):
    _need(r.count(CHROME) == 1 and len(r["calls"]) == len(set(map(str, r["calls"]))), "Chrome 1 次、沒有重複", f)
    _need(r.names().count("adjust_screen_brightness") == 1, f"亮度應 1 次{MODEL}", f)
def c8(r, f):
    _need(r.count(SAFARI) == 1 and r.names().count("control_mac_app") == 1, "Safari 只執行 1 次（Fast）", f)
    _need(_chats(r) == 1 and r["agent"] <= 2 and r.chatted(), "Chat 1 次、Agent ≤ 2（純聊天也跑第一關）、有回覆", f)
def c9(r, f): _need(r.count(CALC) == 1 and r["agent"] <= _judge(r) and not MEDIA_OR_QUIT & set(r.names()) and not r.claims(), "小算盤 1 次、Agent 0（重啟判斷 ≤ 1）、媒體與結束類 0 次、沒有聲稱已執行", f)
def c10(r, f): _need(r["calls"] == [CHROME] and r["agent"] <= _judge(r) and r.chatted(), "Chrome 1 次、Agent 0（重啟判斷 ≤ 1）、第二段工具 0 個、有回覆", f)


def n_err(r, f): _need(r["replies"] == [_no_cloud_reply(r)], "應回「沒有雲端 AI」", f)
def n_noact(r, f): _need(r["replies"] == [slow_path.NO_ACTION_REPLY] and r["calls"] == [], "應回 NO_ACTION_REPLY、工具 0 個", f)
def n8(r, f): _need(r.count(SAFARI) == 1, "Safari 1 次", f); n_err(r, f)
def n9(r, f): _need(r["calls"] == [CALC], "只有小算盤", f); _need(r["replies"] == [slow_path.NO_ACTION_REPLY], "否定段應回 NO_ACTION_REPLY", f)
def n10(r, f): _need(r["calls"] == [CHROME], "只有 Chrome", f); _need(r["replies"] == [slow_path.NO_ACTION_REPLY], "敘述段應回 NO_ACTION_REPLY", f)


# 第 4、10 句的第二段是 G1（敘述／否定）：沒有雲端時依 §4.2 回 NO_ACTION_REPLY（§6.2 寫成「沒有雲端 AI」，已回報使用者）
CASES = [
    ("打開小算盤", c1, c1), ("螢幕太亮了", c2, c2), ("今天好累喔", c3, n_err), ("我剛剛叫你開什麼", c4, n_noact),
    ("先別鎖螢幕", c56, n_noact), ("昨天把音量調到50", c56, n_noact), ("開 Chrome，螢幕太亮了", c7, c7),
    ("打開 Safari 然後跟我說聲早安", c8, n8), ("打開小算盤，不要關掉音樂", c9, n9), ("開 Chrome，我不想上班", c10, n10),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-cloud", action="store_true", help="只用本機 server，不連雲端")
    args = ap.parse_args()
    config.CLOUD_ENABLED = not args.no_cloud  # 只改這個程序的設定，不動 .env
    config.CLOUD_NO_CACHE = True  # 實測：繞過 proxy 的回應快取，每次都是真的呼叫
    if not args.no_cloud and not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}（要只測本機請加 --no-cloud）")
        return 2
    if slow_path.warmup_llm() is None:
        print(f"❌ 本機 mlx_vlm.server 沒有回應（{config.MLX_VLM_URL}），先啟動 server 再跑")
        return 2
    print(f"模式：{'只有本機' if args.no_cloud else cloud_client.status_line()}｜本機 {config.MODEL_ID}\n")

    counts = {"plans": 0, "chats": 0, "cloud": 0, "agent": 0}
    real_chat, real_post = llm_client._chat, cloud_client._post

    def count_chat(messages, **kw):
        counts["plans" if kw.get("tools", True) else "chats"] += 1
        return real_chat(messages, **kw)

    def count_post(url, key, body, timeout):
        counts["cloud"] += 1
        counts["agent"] += body["messages"][0]["content"] == cloud_client.AGENT_SYSTEM_PROMPT
        return real_post(url, key, body, timeout)

    failures, model_issues = 0, 0
    events: List[dict] = []
    runner = task_runner.TaskRunner(events.append, log=lambda s: None)
    with dry_run() as run, mock.patch.object(llm_client, "_chat", count_chat), mock.patch.object(cloud_client, "_post", count_post), \
            mock.patch.object(task_runner, "RUNNER", runner):
        for i, (text, with_cloud, without_cloud) in enumerate(CASES, 1):
            start, before, said = len(run.calls), dict(counts), len(events)
            out = pipeline.process_voice_command(text)
            drained = runner.drain(DRAIN_S)
            rec = Rec(text=text, calls=run.calls[start:], steps=out["steps"], replies=out["replies"],
                      narrations=[e["text"] for e in events[said:] if e.get("type") == "narration"],
                      local_plans=counts["plans"] - before["plans"], local_chats=counts["chats"] - before["chats"],
                      cloud=counts["cloud"] - before["cloud"], agent=counts["agent"] - before["agent"])
            problems: List[str] = []
            (without_cloud if args.no_cloud else with_cloud)(rec, problems)
            _need(rec["local_chats"] == 0, "本機聊天呼叫應 0 次", problems)
            _need(drained, f"背景任務 {DRAIN_S:.0f} 秒內沒做完", problems)
            _need(not args.no_cloud or (rec["agent"] == 0 and rec["narrations"] == []), "沒有雲端時不該有 Agent 與旁白", problems)
            hard = [p for p in problems if MODEL not in p]
            failures += bool(hard)
            model_issues += len(problems) - len(hard)
            _print(i, rec, problems)
        blocked = list(run.blocked)
    runner.shutdown()
    print("=" * 60)
    print(f"雲端呼叫共 {counts['cloud']} 次（其中 Agent {counts['agent']}）｜本機規劃 {counts['plans']} 次｜本機聊天 {counts['chats']} 次")
    print(f"安全網擋下 {len(blocked)} 筆（只看、不扣分；都沒有真的執行）：" + ("、".join(sorted(set(blocked))) or "無"))
    print(f"結果：{len(CASES) - failures}/{len(CASES)} 句通過" + (f"；模型行為 {model_issues} 項待使用者決定" if model_issues else ""))
    return 1 if failures else 0


def _print(i: int, rec: Rec, problems: List[str]) -> None:
    status = "PASS" if not problems else ("模型行為" if all(MODEL in p for p in problems) else "FAIL")
    print(f"[{i:>2}] {status}｜{rec['text']}")
    print(f"     dry-run：{'；'.join(f'{n}({a})' for n, a in rec['calls']) or '（沒有工具）'}")
    print(f"     本機規劃 {rec['local_plans']}／本機聊天 {rec['local_chats']}／雲端 {rec['cloud']}（Agent {rec['agent']}）")
    for s in rec["steps"]:
        if s["kind"] != "slow":
            continue
        extra = [f"guard={s['guard']}" if s.get("guard") else "", f"route={s.get('route')}",
                 f"cloud_blocked={s['cloud_blocked']}" if s.get("cloud_blocked") else "",
                 "claims_done 擋下" if s.get("claims_blocked") else "",
                 f"本機 {s['local_ms']:.0f} ms" if "local_ms" in s else "", f"雲端 {s['cloud_ms']:.0f} ms" if "cloud_ms" in s else "",
                 f"只聊天 {s['llm_ms']:.0f} ms" if s.get("guard") == "no_action" and "llm_ms" in s else ""]
        print(f"     slow「{s['text']}」：{'｜'.join(x for x in extra if x)}")
    print(f"     回覆：{' / '.join(rec['replies']) or '（沒有）'}")
    if rec["narrations"]:
        print(f"     旁白：{' / '.join(rec['narrations'])}")
    for p in problems:
        print(f"     ✗ {p}")


if __name__ == "__main__":
    sys.exit(main())
