"""雙軌整合路由器：正規化 → 切句 → Fast／Slow 依說話順序執行。"""
import contextlib
import time
from typing import Any, Dict, List, Optional, Tuple

from mac_ai import config
from mac_ai.router import task_runner
from mac_ai.router.background import agent
from mac_ai.router.chat import memory
from mac_ai.router.state import sources, weather_followup
from mac_ai.router.intent import catalog
from mac_ai.router.local_tools import local_actions  # noqa: F401  匯入即登錄本機工具（LOCAL_TOOLS），本模組的 run_tool 要靠它
from mac_ai.router.exec.actions import run_tool
from mac_ai.router.exec.exec_context import ExecContext, front_app
from mac_ai.router.intent.fast_path import FastPathMatcher, Match
from mac_ai.router.local_tools.find_tools import record_explicit_search
from mac_ai.router.llm.llm_client import LLMError, LLMUnavailable
from mac_ai.router.text.normalize import log_normalization, normalize_utterance, restore_misheard
from mac_ai.router.intent.query_intent import parse_city_reply, task_intent
from mac_ai.router.slow_path import (TASK_CANCEL_REPLY, TASK_STATUS_REPLY, approve_proposal, chat_lane, execute_slow_path_llm,
                                     local_miss_reply)


def _run_match(match: Match, ctx: ExecContext) -> List[str]:
    """依序執行一個 Fast Path 比對結果的全部動作"""
    return [run_tool(name, args, ctx) for name, args in match.actions]


def _step_status(ctx: ExecContext) -> str:
    if ctx.status:
        return ctx.status
    if any(r.startswith(("❌", "⚠️")) for r in ctx.results):
        return "exec_failed"
    if any(r.startswith("⏭️") for r in ctx.results):
        return "skipped"
    return "ok"


def expand_reason(ctx: ExecContext) -> Optional[str]:
    """這一句要不要讓聊天室主動展開（result 事件的 expand）：screen 看畫面成功 → chat 模型寫了回覆 → complex 動作數或回覆字數過門檻；
    都不是回傳 None（事件不帶這個欄位）。只看這一句的 ctx，不讀前景、不碰網路。chat_reply 是回覆不是動作，不算進動作數"""
    if any(name == "read_screen" and ok for name, _, ok in ctx.calls):
        return "screen"
    if ctx.ai_reply:
        return "chat"
    if sum(1 for name, _, _ in ctx.calls if name != "chat_reply") >= config.EXPAND_MIN_ACTIONS:
        return "complex"
    if sum(len(r.strip()) for r in ctx.replies) > config.EXPAND_REPLY_CHARS:
        return "complex"
    return None


def _outcome(ctx: ExecContext, stages: dict, steps: list, total_ms: float) -> dict:
    outcome: Dict[str, Any] = {"stages": stages, "steps": steps, "replies": ctx.replies, "total_ms": total_ms}
    expand = expand_reason(ctx)
    if expand:
        outcome["expand"] = expand
    return outcome


def _recover_slow_segment(clauses: List[str], matcher: FastPathMatcher, ctx: ExecContext, err: LLMError) -> List[str]:
    """LLM 不可用時的補救：有 Fast 候選（歧義而被擋下的第 1 名）就執行；沒有就告知使用者。
    被安全守門擋下的句子沒有候選，不會執行"""
    ctx.status = "llm_unavailable" if isinstance(err, LLMUnavailable) else "llm_error"
    logs = []
    for clause in clauses:
        cand = matcher.match(clause, candidates=True)
        if cand is not None:
            logs += [f"[Fallback | {cand.note}] {r}" for r in _run_match(cand, ctx)]
            ctx.status = "fallback"
        else:
            msg = f"⚠️ AI 服務無法使用（{err}），這句沒有處理：「{clause}」"
            ctx.replies.append(msg)
            logs.append(msg)
    return logs


def _escalate_to_llm(text: str, step: dict, ctx: ExecContext, run: Match, matcher: FastPathMatcher) -> List[str]:
    """ctx.escalate 有三種：{"kind": "chat", "note", "fallback"}（「我住 X」已在背景記下居住地）→ 同一步只聊天，不執行任何工具；
    {"kind": "slow"}（web_answer 沒有雲端可用）→ 照沒有雲端時的路線：
    不做直接回答判斷再比對一次（查一下周杰倫是誰 → 開網頁），沒命中才整句交給本機 Slow Path；
    其餘是本機搜尋 0 筆、又沒有明確的本機證據（例如『打開 python 教學』）：同一步把原句交給模型判斷。
    模型只決定要不要上網；網頁搜尋的關鍵字一律用使用者的原話（不用模型改寫的字）。
    沒有選任何動作或 LLM 不可用，都回保底的『找不到』並說明原因"""
    miss, ctx.escalate = ctx.escalate, None
    if miss.get("kind") == "chat":
        print("💬 [已在背景處理，接著聊天]")
        return chat_lane("reply", text, ctx, step, miss["fallback"], note=miss["note"], unmet=miss["fallback"])
    if miss.get("kind") == "slow":  # web_answer 沒有雲端可用：行為與沒有雲端時相同（U13、A16）
        legacy = matcher.match(text, whole=ctx.normalized, answer=False)
        if legacy is not None:
            print("↩️ [沒有雲端，照原本的路線]")
            logs = _run_match(legacy, ctx)
            if ctx.escalate is not None:  # 原本的路線也可能轉交（例如找檔案 0 筆）
                logs = logs + _escalate_to_llm(text, step, ctx, legacy, matcher)
            return logs
        print("🧠 [沒有雲端，交給本機 AI]")
        try:
            return execute_slow_path_llm(text, step, ctx)
        except LLMError as e:
            ctx.status = "llm_unavailable" if isinstance(e, LLMUnavailable) else "llm_error"
            msg = f"⚠️ AI 服務無法使用（{e}），這句沒有處理：「{text}」"
            ctx.replies.append(msg)
            return [msg]
    t = time.perf_counter()
    query = run.intent.query if run.intent is not None and run.intent.query else miss["label"]
    miss["query"] = restore_misheard(ctx.normalized, query, ctx.misheard, getattr(run, "start", 0))
    step["extract_ms"] = (time.perf_counter() - t) * 1000  # 原話查詢（含誤聽還原）的運算時間
    step["escalated"] = miss
    if front_app(ctx, "browser"):  # 使用者正在看瀏覽器：本機沒有就是要上網找，不必再問模型
        miss["to"] = "web"
        print(f"🌐 [本機沒有「{miss['label']}」，前景是瀏覽器，直接上網找]")
        return [run_tool("context_search", {"query": miss["query"]}, ctx)]
    print(f"🧠 [本機沒有「{miss['label']}」，轉交 AI 判斷]")
    try:
        return execute_slow_path_llm(text, step, ctx, local_miss=miss)
    except LLMError as e:
        ctx.status = "llm_unavailable" if isinstance(e, LLMUnavailable) else "llm_error"
        msg = local_miss_reply(miss, f"AI 目前無法判斷要不要上網找（{e}）")
        ctx.replies.append(msg)
        return [msg]


def _task_control(text: str, step: dict, ctx: ExecContext, runner: task_runner.TaskRunner) -> List[str]:
    """任務控制（計畫 §2.2）：status → Chat 照看板實際狀態說；cancel → 取消最新的進行中任務（下一次 tick 前生效，做完的不復原）→ Chat 應一聲。
    不呼叫 Agent、不執行任何電腦操作"""
    intent = step["task_control"] = task_intent(text)
    board = runner.tm.board(quiet=intent == "status")  # 好了沒也照實說規劃中的靜默任務（W-3）
    if intent == "cancel":
        task = runner.tm.active()[-1]
        runner.tm.cancel(task.id)
        step["task_id"] = task.id
        board = [b for b in board if b["task_id"] != task.id]
        return [f"⏹️ 取消背景任務 #{task.id}"] + chat_lane("cancelled", text, ctx, step, TASK_CANCEL_REPLY.format(task.intent),
                                                           fact=task.fact, board=board)
    return chat_lane("status", text, ctx, step, TASK_STATUS_REPLY.format("、".join(f"「{b['intent']}」" for b in board)), board=board)


def process_voice_command(stt_text: str) -> dict:
    """依說話順序執行。命中 Fast Path 的子句各自成一步；連續未命中的子句合併成一步送 LLM。
    回傳 {"stages", "steps": [{kind, text, ms, status, logs, ...}], "replies", "total_ms"}，ms 含該步的執行時間。
    有背景任務執行器（task_runner.RUNNER）時整句算前景：任務的下一步等這句做完、旁白等前景講完"""
    runner = task_runner.RUNNER
    with runner.foreground() if runner is not None else contextlib.nullcontext():
        return _process(stt_text, runner)


def _process(stt_text: str, runner: Optional[task_runner.TaskRunner]) -> dict:
    print(f"\n🎙️ 收到語音辨識文字：「{stt_text}」")
    start_time = time.perf_counter()
    catalog.DEFAULT.refresh_if_stale()  # 已安裝 App 清單超過一段時間就重掃（在指令執行緒做，不影響收音）

    t = time.perf_counter()
    misheard: List[Tuple[str, str]] = []
    normalized = normalize_utterance(stt_text, misheard)
    stages = {"normalize_ms": (time.perf_counter() - t) * 1000}
    log_normalization(stt_text, normalized)
    stt_text = normalized

    pending_source = sources.STORE.take()  # 每一句開頭取走：上一句回答後的「要打開來源嗎？」只有緊接著的這一句能回答
    pending_weather = weather_followup.STORE.take()  # 同上：天氣冷啟動後，只有緊接著的這一句能只說縣市
    matcher = FastPathMatcher()
    t = time.perf_counter()
    clauses = matcher.split_clauses(stt_text)
    stages["split_ms"] = (time.perf_counter() - t) * 1000
    print(f"✂️ 子句切分結果：{clauses}")
    # 待確認的提議（計畫 2026-12-15-chat-agent-handoff §3.4）：只有緊接著的這一句能回答；整句只有肯定才核准，其他一律先作廢（不出聲）再照原路走
    proposal = runner.take_proposal() if runner is not None else None
    approve = proposal is not None and len(clauses) == 1 and sources.is_yes(clauses[0])
    if proposal is not None and not approve:
        runner.decline(proposal)

    t = time.perf_counter()
    segments: List[Tuple[str, List[str], Optional[Match]]] = []
    cursor = 0
    for clause in clauses:
        pos = stt_text.find(clause, cursor)  # 子句在整句中的位置（還原誤聽詞時用）
        if pos >= 0:
            cursor = pos + len(clause)
        if approve:
            segments.append(("approve", [clause], None))
            continue
        control = task_intent(clause) if runner is not None and len(clauses) == 1 else None
        if control and runner.tm.active(quiet=control == "status"):  # 有進行中的任務才算（§2.2）；好了沒連規劃中的靜默任務也算（W-3）
            segments.append(("task", [clause], None))
            continue
        if control == "cancel":  # 只有規劃中的靜默任務：靜默取消，這一句照原路走（計畫 2026-12-15-chat-agent-handoff §3.5）
            for task in runner.tm.active(quiet=True):
                runner.tm.cancel(task.id)
        if pending_source and len(clauses) == 1 and sources.is_yes(clause):
            run = Match([("open_source", {"url": pending_source})], note="打開上一個回答的來源")  # match() 看不到待決狀態，所以不在 Fast Path 規則裡
        elif pending_weather and len(clauses) == 1 and (city := parse_city_reply(clause)):  # 冷啟動問的是「你住哪裡」：回答當成居住地（C1）
            day, part = pending_weather
            run = Match([("get_weather", {"city": city, "day": day, "part": part, "set_home": "cold_start_reply"})],
                        note="冷啟動後回答的縣市")
        else:
            run = matcher.match(clause, whole=stt_text)  # 整句：其他子句明說要看畫面時，查詢子句也開網頁
        if run:
            run.start = max(pos, 0)
            segments.append(("fast", [clause], run))
        elif segments and segments[-1][0] == "slow":
            segments[-1][1].append(clause)
        else:
            segments.append(("slow", [clause], None))
    stages["match_ms"] = (time.perf_counter() - t) * 1000

    ctx = ExecContext(misheard=misheard, normalized=stt_text, runner=runner)
    steps = []
    noted = 0
    for kind, texts, run in segments:
        text = "，".join(texts)
        step_start = time.perf_counter()
        step: Dict[str, Any] = {"kind": kind, "text": text}
        ctx.step, ctx.utterance, ctx.results, ctx.status, ctx.escalate = step, text, [], None, None
        if kind == "task":
            logs = _task_control(text, step, ctx, runner)
            step["ms"] = (time.perf_counter() - step_start) * 1000
        elif kind == "approve":
            logs = approve_proposal(text, ctx, step, proposal)
            step["ms"] = (time.perf_counter() - step_start) * 1000
        elif kind == "fast":
            logs = _run_match(run, ctx)
            step["match"] = {"confidence": run.confidence, "note": run.note}
            if run.intent is not None:
                step["intent"] = run.intent.to_log()
            for log in logs:
                print(f"⚡ [Fast Path | {(time.perf_counter() - step_start) * 1000:.2f}ms] 「{text}」 -> {log}")
            if ctx.escalate is not None:
                more = _escalate_to_llm(text, step, ctx, run, matcher)
                for log in more:
                    print(f"   {log}")
                logs = logs + more
            step["ms"] = (time.perf_counter() - step_start) * 1000
        else:
            print(f"🧠 [轉交 Slow Path AI 軌道] 待解析語句：「{text}」")
            try:
                logs = execute_slow_path_llm(text, step, ctx)
            except LLMError as e:
                logs = _recover_slow_segment(texts, matcher, ctx, e)
            step["ms"] = (time.perf_counter() - step_start) * 1000
            print(f"🤖 [Slow Path | {step['ms']:.0f}ms，其中 LLM {step.get('llm_ms', 0):.0f}ms]")
            for log in logs:
                print(f"   {log}")
        step["status"] = _step_status(ctx)
        if runner is not None:
            runner.note_foreground(ctx.calls[noted:])  # 動作帳（W-2、X-1）：每一段做完就記，下一段啟動的任務才排在它後面
            noted = len(ctx.calls)
        if kind == "fast" and run.query is not None and step["status"] == "ok" and "escalated" not in step:
            record_explicit_search(run.query, ctx)  # 明說範圍的找／搜尋記常搜名詞（0 筆、失敗、轉交的不記）
        step["logs"] = logs
        steps.append(step)
    ctx.step = None
    memory.STORE.add(stt_text, ctx.calls, ctx.replies)  # 下一句的「它」與雲端的最近對話
    acted = [c for c in ctx.calls if c[0] != "chat_reply"]
    if acted:  # 工具歷程軌道：只記電腦操作（chat_reply 只是回話的標記）；事實句給 Chat 看（不放網址、路徑、原始結果）
        fact = "，".join(dict.fromkeys(agent.describe(name, args, ok) for name, args, ok in acted))
        memory.STORE.add_action(stt_text, acted, fact_summary=fact, status="ok" if all(ok for _, _, ok in acted) else "failed")

    total_ms = (time.perf_counter() - start_time) * 1000
    for reply in ctx.replies:
        print(f"💬 回覆：{reply}")
    print(f"⏱️ 階段：normalize {stages['normalize_ms']:.2f}ms｜split {stages['split_ms']:.2f}ms｜match {stages['match_ms']:.2f}ms")
    print(f"⏱️ 全部完成：{total_ms:.0f}ms（{len(steps)} 步）")
    return _outcome(ctx, stages, steps, total_ms)


def process_choice(msg: dict) -> dict:
    """桌面角色點選清單：{"list_id", "n", "action"}。和語音『第 N 個』走同一個 pick_choice，回傳格式同 process_voice_command"""
    start = time.perf_counter()
    ctx = ExecContext()
    step: Dict[str, Any] = {"kind": "fast", "text": f"選擇第 {msg['n']} 筆（{'打開' if msg['action'] == 'open' else '顯示'}）"}
    ctx.step, ctx.utterance = step, step["text"]
    logs = [run_tool("pick_choice", {"n": msg["n"], "action": msg["action"], "list_id": msg["list_id"]}, ctx)]
    step["ms"] = (time.perf_counter() - start) * 1000
    step["status"] = _step_status(ctx)
    step["logs"] = logs
    ctx.step = None
    print(f"\n🖱️ {step['text']} -> {logs[0]}")
    return _outcome(ctx, {}, [step], step["ms"])
