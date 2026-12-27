"""cloud_client：.env 讀取與權限、回應快取開關、洩漏思考內容與簡體字的清理（假雲端）"""
import os
import sys

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.llm import cloud_client
from mac_ai.stt import completeness
from support.fakes.cloud_script import Script


# ---------- .env ----------
def test_parse_env_formats():
    text = "\n# 註解\nAI_API_KEY=abc\nexport AI_MODEL=\"X Y\"\nAI_API_URL='https://u'\n壞掉的一行\nNO EQUALS\nEMPTY=\n=novalue\n"
    assert config.parse_env(text) == {"AI_API_KEY": "abc", "AI_MODEL": "X Y", "AI_API_URL": "https://u", "EMPTY": ""}


def test_env_var_beats_file_and_missing_is_empty(monkeypatch, tmp_path):
    f = tmp_path / "a.env"
    f.write_text("AI_MODEL=from-file\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", f)
    config.reset_env_cache()
    assert config.env_value("AI_MODEL") == "from-file" and config.env_value("NOPE") == ""
    monkeypatch.setenv("AI_MODEL", "from-env")
    assert config.env_value("AI_MODEL") == "from-env"
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "missing.env")
    config.reset_env_cache()
    monkeypatch.delenv("AI_MODEL")
    assert config.env_value("AI_MODEL") == ""


def test_example_env_copied_as_is_keeps_cloud_disabled(monkeypatch, tmp_path):
    f = tmp_path / "copied.env"
    f.write_bytes((config.ROOT / ".env.example").read_bytes())
    f.chmod(0o600)
    monkeypatch.setattr(config, "ENV_PATH", f)
    config.reset_env_cache()
    assert config.env_value("AI_API_URL") == "https://chatapi.ntubimdbirc.tw" and config.env_value("AI_MODEL") == "BIRC-LLM"
    assert config.env_value("AI_API_KEY") == ""
    assert cloud_client.settings() is None and not cloud_client.available()
    assert "未設定" in cloud_client.status_line()


@pytest.mark.parametrize("line", ["AI_API_KEY=", "AI_API_KEY=   "])
def test_blank_key_disables_cloud(cloud, monkeypatch, tmp_path, line):
    f = tmp_path / "blank.env"
    f.write_text(f"AI_API_URL=https://cloud.test\nAI_MODEL=M\n{line}\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", f)
    config.reset_env_cache()
    assert cloud_client.settings() is None


def test_http_url_disables_cloud_and_warns_once(cloud, monkeypatch, tmp_path, capsys):
    f = tmp_path / "http.env"
    f.write_text(f"AI_API_URL=http://cloud.test\nAI_MODEL=M\nAI_API_KEY={KEY}\n", encoding="utf-8")
    f.chmod(0o600)
    monkeypatch.setattr(config, "ENV_PATH", f)
    config.reset_env_cache()
    assert cloud_client.settings() is None and cloud_client.settings() is None
    out = capsys.readouterr().out
    assert out.count("不是 https") == 1 and KEY not in out


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 沒有 Unix 權限位元，chmod 設不出「其他人可讀」")
def test_loose_env_permission_warns_once(cloud, capsys):
    config.ENV_PATH.chmod(0o644)
    assert cloud_client.settings() is not None and cloud_client.settings() is not None
    assert capsys.readouterr().out.count("chmod 600") == 1


def test_strict_env_permission_does_not_warn(cloud, capsys):
    assert cloud_client.settings() is not None
    assert "chmod" not in capsys.readouterr().out


def test_windows_never_suggests_chmod(cloud, monkeypatch, capsys):
    """Windows 的 st_mode 永遠像「其他使用者可讀」，chmod 也沒作用：不提醒"""
    monkeypatch.setattr(cloud_client, "_WINDOWS", True)
    config.ENV_PATH.chmod(0o644)
    assert cloud_client.settings() is not None and "chmod" not in capsys.readouterr().out


def test_cloud_enabled_false_means_local_only(cloud, monkeypatch):
    monkeypatch.setattr(config, "CLOUD_ENABLED", False)
    assert cloud_client.settings() is None and "已關閉" in cloud_client.status_line()


def test_key_never_enters_os_environ_or_child_process_env(cloud):
    from mac_ai.services import ui_service
    assert cloud_client.settings() is not None
    assert "AI_API_KEY" not in os.environ
    env = ui_service("ws://x", "http://x/health").env or {}
    assert KEY not in "".join(env.values()) and "AI_API_KEY" not in env


# ---------- 熔斷範圍（ADR 0037：逾時一律不熔斷，只是保險值）----------
def _http_error(code):
    import io
    import urllib.error
    return urllib.error.HTTPError("https://cloud.test", code, "err", {}, io.BytesIO(b""))


def test_timeout_raises_but_keeps_the_cloud_available(cloud):
    cloud.reply = OSError("timed out")
    meta: dict = {}
    with pytest.raises(cloud_client.CloudError, match="逾時"):
        cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert meta["status"] == "timeout" and meta["breaker"] == "skipped" and cloud_client.available()


@pytest.mark.parametrize("err", [OSError("connection refused"), _http_error(429), _http_error(500)])
def test_connection_429_and_5xx_still_trip_the_breaker_for_30_seconds(cloud, monkeypatch, err):
    now = [1000.0]
    monkeypatch.setattr(cloud_client.time, "monotonic", lambda: now[0])
    cloud.reply = err
    meta: dict = {}
    with pytest.raises(cloud_client.CloudError):
        cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert meta["breaker"] == "tripped" and not cloud_client.available()
    now[0] += config.BREAKER_COOLDOWN_S - 0.1
    assert not cloud_client.available()
    now[0] += 0.2
    assert cloud_client.available() and config.BREAKER_COOLDOWN_S == 30.0


def test_default_timeout_is_the_safety_value(cloud, monkeypatch):
    seen = []
    monkeypatch.setattr(cloud_client, "_post", lambda url, key, body, timeout: seen.append(timeout) or {"choices": [{"message": {"content": "x"}}]})
    cloud_client.chat([{"role": "user", "content": "x"}])
    assert seen == [config.CLOUD_SAFETY_TIMEOUT_S] == [60.0]


def test_success_and_bad_response_have_no_breaker_field(cloud, monkeypatch):
    meta: dict = {}
    cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert "breaker" not in meta
    monkeypatch.setattr(cloud_client, "_post", lambda *a: {"oops": 1})
    meta = {}
    with pytest.raises(cloud_client.CloudError):
        cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert "breaker" not in meta and cloud_client.available()


# ---------- 回應快取開關 ----------
def test_no_cache_flag_is_on_for_chat_and_off_for_the_agent_plan(cloud, monkeypatch, runner):
    cloud.reply = script = Script(agent=[], chat=["哼，知道了"])
    r.process_voice_command("今天心情不錯")  # 前景 Chat 回話＋背景 Agent 規劃
    runner.finish()
    assert script.bodies["chat"] and script.bodies["agent"]
    assert all(b["cache"] == {"no-cache": True} for b in script.bodies["chat"])  # Chat 永遠繞過回應快取（同一句再說要有新回答）
    assert all("cache" not in b for b in script.bodies["agent"])                 # 預設：Agent 規劃維持 proxy 快取
    monkeypatch.setattr(config, "CLOUD_NO_CACHE", True)
    r.process_voice_command("今天心情不佳")
    runner.finish()
    assert all(b["cache"] == {"no-cache": True} for b in script.bodies["agent"][1:])  # 開關開啟：Agent 規劃也帶 no-cache


# ---------- 洩漏的思考內容、重複段落、殘留簡體的量測定義 ----------
LEAK = ("```thinking\nThe user is asking how to write a Python for loop. I need to reply within 60 characters.\n"
        "Let me count: \"for i in range(5): 縮排\"\n```\n\nfor i in range(5): 接著縮排寫迴圈內容喔～\n\n\nfor i in range(5): 接著縮排寫迴圈內容喔～")


def test_clean_text_strips_thinking_fence_and_duplicate_paragraphs():
    assert cloud_client.clean_text(LEAK) == "for i in range(5): 接著縮排寫迴圈內容喔～"
    assert cloud_client.clean_text("```thinking\n推理到一半沒有結尾") == ""           # 沒結尾的整段丟掉
    assert cloud_client.clean_text("```python\nprint(1)\n```") == "```python\nprint(1)\n```"   # 一般程式碼區塊不動
    assert cloud_client.clean_text("好的～\n\n好的～\n\n再見") == "好的～\n\n再見"          # 只合併連續重複
    assert cloud_client.clean_text("A\n\nB\n\nA") == "A\n\nB\n\nA"


def test_residual_simplified_ignores_chars_without_a_traditional_form():
    assert hant.residual_simplified("好嘞，喇叭已經靜音囉") == []            # 『嘞』是方言字，ICU 沒有繁體對應
    assert sorted(hant.residual_simplified("远离螢幕")) == sorted(["远", "离"])
    assert hant.residual_simplified(hant.hans_to_hant("远离螢幕")) == []


def test_cloud_prompt_pins_length_single_line_and_traditional_rules():
    """這幾條是 2026-11-16 A/B 實測出來的（見 cloud_client 註解）：改動前後要重跑 `pytest -m cloud -s -k reply_quality`"""
    p = cloud_client.CLOUD_SYSTEM_PROMPT
    assert "只有一行" in p and "不超過 50 個字" in p and "不可夾雜任何簡體字" in p and "不貼程式碼" in p
    assert "不可夾雜任何簡體字" in cloud_client.CLOUD_VISION_SYSTEM_PROMPT   # 看圖的回覆也要純繁體
    assert "最多五句話" in cloud_client.CLOUD_VISION_SYSTEM_PROMPT          # 看圖的長度規則不動（沒有 A/B 過）


# ---------- 取樣參數（計畫 v1_0_chat_agent §6.1、A2）----------
def test_no_sampling_keeps_the_body_exactly_as_before(cloud):
    cloud_client.chat([{"role": "user", "content": "x"}])
    cloud_client.chat([{"role": "user", "content": "x"}], sampling=None)
    cloud_client.chat([{"role": "user", "content": "x"}], sampling={})
    assert all(set(b) == {"model", "messages", "max_tokens", "reasoning_effort"} for b in cloud.requests)
    assert all(b["reasoning_effort"] == config.CLOUD_REASONING_EFFORT for b in cloud.requests)


def test_sampling_overrides_and_adds_whitelisted_keys(cloud):
    chat = {"temperature": 0.8, "min_p": 0.06, "presence_penalty": 0.4, "repetition_penalty": 1.0, "reasoning_effort": "none"}
    cloud_client.chat([{"role": "user", "content": "x"}], max_tokens=120, sampling=chat)
    cloud_client.chat([{"role": "user", "content": "x"}], max_tokens=4096, sampling={"reasoning_effort": "medium"})
    a, b = cloud.requests
    assert {k: a[k] for k in chat} == chat and a["max_tokens"] == 120
    assert b["reasoning_effort"] == "medium" and not {"temperature", "min_p", "presence_penalty", "repetition_penalty"} & set(b)


def test_unknown_sampling_key_is_a_programming_error_and_sends_nothing(cloud):
    with pytest.raises(ValueError, match="top_k"):
        cloud_client.chat([{"role": "user", "content": "x"}], sampling={"top_k": 20})
    assert cloud.requests == []


def test_reasoning_tokens_are_recorded_only_when_the_server_reports_them(cloud, monkeypatch):
    meta: dict = {}
    cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert "reasoning_tokens" not in meta
    monkeypatch.setattr(cloud_client, "_post", lambda *a: {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
                                                            "usage": {"completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 42}}})
    cloud_client.chat([{"role": "user", "content": "x"}], meta=meta)
    assert meta["reasoning_tokens"] == 42 and meta["completion_tokens"] == 50


# ---------- 背景 Agent 的提示詞與工具（計畫 v1_0_chat_agent §3.1、A1）----------
def _spec_agent_prompt() -> str:
    import re
    text = (config.ROOT / "docs" / "guides" / "prompt-spec.md").read_text(encoding="utf-8")
    return re.search(r"```markdown\n(.*?)\n```", text.split("### 6.1", 1)[1], re.DOTALL).group(1)


def test_agent_prompt_is_the_spec_verbatim_markdown():
    p = cloud_client.AGENT_SYSTEM_PROMPT
    assert p == _spec_agent_prompt()
    assert [l for l in p.splitlines() if l.startswith("#")] == ["# 角色", "# 輸出規則", "# 工具規則", "# 輸入說明", "# 衝突時的優先順序"]
    assert "<" not in p



# ---------- 前景 Chat 的提示詞（計畫 v1_0_chat_agent §6.2、A1）----------
def _spec_chat_prompt() -> str:
    import re
    text = (config.ROOT / "docs" / "guides" / "chat-prompt.md").read_text(encoding="utf-8")
    return re.search(r"```text\n(.*?)\n```", text.split("## 1.", 1)[1], re.DOTALL).group(1)


def test_chat_prompt_is_the_guide_verbatim_and_has_no_markup_or_tool_names():
    p = cloud_client.CHAT_SYSTEM_PROMPT
    assert p == _spec_chat_prompt()
    assert not any(c in p for c in "<>#") and "70 個字" in p
    tools = set(cloud_client.agent_schemas(True)) | {"front_action", "site_search", "web_answer"}
    assert not any(t in p for t in tools) and not any(w in p for w in ("名稱對照", "目前視窗", "截圖", "畫面"))


def test_no_cache_argument_adds_cache_control_for_one_request(cloud):
    cloud_client.chat([{"role": "user", "content": "x"}], no_cache=True)
    cloud_client.chat([{"role": "user", "content": "x"}])
    assert cloud.requests[0]["cache"] == {"no-cache": True} and "cache" not in cloud.requests[1]


def test_cloud_prompt_is_unchanged_by_the_chat_lane():
    assert cloud_client.CLOUD_SYSTEM_PROMPT.startswith("<assistant>") and cloud_client.CHAT_SYSTEM_PROMPT != cloud_client.CLOUD_SYSTEM_PROMPT

@pytest.mark.parametrize("web, n", [(True, 11), (False, 10)])
def test_agent_tools_split_power_and_mask_power_for_chat_origin(web, n):
    names = [t["function"]["name"] for t in cloud_client.agent_tools(web)]
    assert len(names) == n
    assert names[names.index("system_power_action") + 1] == "dark_mode"  # 拆開的兩個放在原本的位置
    assert ("web_answer" in names) is web
    chat = [t["function"]["name"] for t in cloud_client.agent_tools(web, origin="chat")]
    assert chat == [x for x in names if x != "system_power_action"] and "dark_mode" in chat  # 投機任務照常能切深色模式
    cloud = [t["function"]["name"] for t in cloud_client.cloud_tools(web)]
    assert "dark_mode" not in cloud  # 雲端工具清單本身不動
    from mac_ai.router.llm.tools import TOOLS_SCHEMA
    assert "dark_mode" not in [t["function"]["name"] for t in TOOLS_SCHEMA]  # TOOLS_SCHEMA 不動（紅線 2）


@pytest.mark.parametrize("call, ok", [
    (("dark_mode", {"action": "dark_mode_on"}), True), (("system_power_action", {"action": "sleep"}), True),
    (("dark_mode", {"action": "sleep"}), False), (("dark_mode", {"action": "lock_screen"}), False),
    (("system_power_action", {"action": "dark_mode_on"}), False), (("system_power_action", {"action": "toggle_dark_mode"}), False),
])
def test_agent_split_tools_only_accept_their_own_actions(call, ok):
    from mac_ai.router.llm.tools import validate_tool_call
    clean, err = validate_tool_call(*call, cloud_client.agent_schemas(True))
    assert (err is None) is ok


def test_agent_dark_mode_runs_the_local_power_tool_and_shares_its_block():
    from mac_ai.router import slow_path
    from support.fakes.cloud import tc
    call = [tc("dark_mode", {"action": "dark_mode_on"})]
    calls, rejected, _ = slow_path.validate_calls(call, "開深色模式", None, None, set(), cloud_client.agent_schemas(True))
    assert calls == [("dark_mode", {"action": "dark_mode_on"})] and rejected == []  # 驗證回 Agent 的名稱，執行時才換
    assert cloud_client.CLOUD_TOOL_TARGETS["dark_mode"] == "system_power_action"
    meta: dict = {}
    calls, _, _ = slow_path.validate_calls(call, "開深色模式", None, meta, set(), cloud_client.agent_schemas(True), {"system_power_action"})
    assert calls == [] and meta["cloud_blocked"] == ["dark_mode"]  # 這一句 Fast Path 用過本機同名工具 → 封鎖


# ---------- 簡體字轉換（hant）----------
from mac_ai.router.text import hant  # noqa: E402
from support.fakes.cloud import KEY

LEAKED = "欢别献则创历医远协沟长办专动认简内暂"  # 2026-11-16 實測雲端回覆裡殘留的簡體字
LEAKED_FIXED = "歡別獻則創歷醫遠協溝長辦專動認簡內暫"


def test_hant_converts_every_simplified_char_seen_in_cloud_replies():
    assert hant.hans_to_hant(LEAKED) == LEAKED_FIXED
    assert hant.hans_to_hant("睡前一小時远离螢幕，体验气氛网络") == "睡前一小時遠離螢幕，體驗氣氛網絡"  # 離／體／氣／網 是 Big5 編得出來的簡體字
    assert not hant.has_simplified(hant.hans_to_hant(LEAKED + "离体气网"))


def test_hant_keeps_traditional_text_and_ambiguous_chars_untouched():
    same = ["退回路徑 皇后 只有 乾杯 迴圈 回覆 一隻貓", "于右任 云林 干貝 北斗 茶几 風采 范仲淹 征服 沉默 恒春", "臺灣 裡面 麵包 頭髮 Docker 是 container；VM → 虛擬機，OK！", ""]
    for text in same:
        assert hant.hans_to_hant(text) == text and not hant.has_simplified(text)


def test_hant_only_changes_simplified_positions():
    text = "退回路徑，睡前远离螢幕。皇后说：乾杯！"
    out = hant.hans_to_hant(text)
    assert out == "退回路徑，睡前遠離螢幕。皇后說：乾杯！"
    assert all(a == b for a, b in zip(text, out) if not hant._simplified(a))


def test_hant_curated_list_is_all_convertible_and_not_ambiguous():
    for ch in hant._SIMPLIFIED_IN_BIG5:
        out = hant._icu(ch)
        assert out and out != ch and len(out) == 1, ch
    assert not set("后干于云斗几采范征沉恒占复并舍丑") & hant._SIMPLIFIED_IN_BIG5  # 繁體也在用的字不能放進清單


def test_hant_fails_safe(monkeypatch):
    monkeypatch.setattr(hant, "_icu", lambda t: None)
    assert hant.hans_to_hant("远离") == "远离"                  # ICU 失敗
    monkeypatch.setattr(hant, "_icu", lambda t: t + "多一個字")
    assert hant.hans_to_hant("远离") == "远离"                  # 長度不符
    monkeypatch.setattr(hant, "_icu", lambda t: (_ for _ in ()).throw(OSError("boom")))
    assert hant.hans_to_hant("远离") == "远离"                  # 例外
    assert hant.hans_to_hant("") == ""


def test_hant_missing_library_returns_input(monkeypatch):
    monkeypatch.setattr(hant, "_lib", None)
    monkeypatch.setattr(hant, "_load_failed", False)
    monkeypatch.setattr(hant.pinyin, "_icu", {})
    monkeypatch.setattr(hant.ctypes, "CDLL", lambda *a: (_ for _ in ()).throw(OSError("no lib")))
    assert hant.hans_to_hant("远离") == "远离" and (hant._load_failed or hant.pinyin._icu == {"Hans-Hant": None})


def test_hant_skips_icu_without_simplified_chars(monkeypatch):
    calls = []
    monkeypatch.setattr(hant, "_icu", lambda t: calls.append(t) or None)
    hant.hans_to_hant("全部都是繁體字與 English，沒有簡體")
    assert calls == []  # 沒有簡體字就不呼叫 ICU


def test_hant_is_fast():
    import time
    text = "Docker 是容器化技術；VM 则是整套虛擬一台電腦，睡前一小時远离螢幕喔～" * 3  # 約 100 字
    t = time.perf_counter()
    for _ in range(1000):
        hant.hans_to_hant(text)
    assert (time.perf_counter() - t) / 1000 < 0.001  # 實測約 0.1 ms


def test_clean_text_uses_both_dictionary_and_icu():
    out = cloud_client.clean_text("\n## 標題\n**重點**：今天适合学习，睡前远离螢幕，体验很好\n</thinking>")
    assert out == "標題\n重點：今天適合學習，睡前遠離螢幕，體驗很好" and not hant.has_simplified(out)


def test_hot_paths_never_call_hans_to_hant(monkeypatch):
    calls = []
    monkeypatch.setattr(hant, "hans_to_hant", lambda t: calls.append(t) or t)
    monkeypatch.setattr(cloud_client, "hans_to_hant", hant.hans_to_hant)
    from support.corpus.typo_corpus import CASES
    for _, text, _, _ in CASES:
        r.normalize_utterance(text)
        completeness.classify(text)
    assert calls == []


def test_docs_are_not_corrupted_by_conversion():
    """全部繁體文件逐行轉換：被改的行都含確定是簡體的字（文件裡本來就在舉例簡體字的那幾行），沒有別的行被動到"""
    files = [config.ROOT / f for f in ("README.md", "AGENTS.md", "ARCHITECTURE.md")]
    files += sorted((config.ROOT / "docs").rglob("*.md"))
    lines = [l for f in files for l in f.read_text(encoding="utf-8").splitlines()]
    changed = [l for l in lines if hant.hans_to_hant(l) != l]
    assert len(lines) > 1000 and all(hant.has_simplified(l) for l in changed)
    assert len(changed) <= 20, len(changed)  # 2026-11-21 實測 5626 行中 14 行（說明簡體字的例子，多在還原的舊計畫書）
