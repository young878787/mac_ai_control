"""假雲端的劇本（計畫 §10.1 ScriptedCloud 的精簡版）：依 system 分流，各自一個佇列，當成 cloud fixture 的 reply。

    cloud.reply = script = Script(agent=[[tc("set_system_volume", {"level": 30})]], chat=["哼，交給本座"])
    out = r.process_voice_command("...")   # 前景：Agent 線先啟動任務、再呼叫 Chat（opening／reply_check）
    runner.run(); runner.narrate()          # 背景：Agent 規劃、執行、旁白
    script.bodies["agent"]                  # 依序記下每一種請求的 body

分流：AGENT_SYSTEM_PROMPT → agent、CHAT_SYSTEM_PROMPT → chat（前景與旁白）、其餘（web_answer 回答那次用 CLOUD_SYSTEM_PROMPT）→ answer。
佇列的每一項：tool_call 清單 → {"tool_calls": [...]}；字串 → {"content": 字串}；dict 原樣；Exception 拋出；callable(body) 先呼叫。
佇列用完：agent 回空計畫（EMPTY）、chat 回 CHAT_DEFAULT、answer 回 ANSWER_DEFAULT。"""
from mac_ai.router.llm import cloud_client
from support.fakes.llm import message

CHAT_DEFAULT = "哼，知道了啦"
ANSWER_DEFAULT = "查不到"


class Script:
    def __init__(self, agent=(), chat=(), answer=()):
        self.queues = {"agent": list(agent), "chat": list(chat), "answer": list(answer)}
        self.bodies = {"agent": [], "chat": [], "answer": []}

    @staticmethod
    def kind(body) -> str:
        system = body["messages"][0]["content"]
        if system == cloud_client.AGENT_SYSTEM_PROMPT:
            return "agent"
        if system == cloud_client.CHAT_SYSTEM_PROMPT:
            return "chat"
        return "answer"

    def __call__(self, body):
        kind = self.kind(body)
        self.bodies[kind].append(body)
        queue = self.queues[kind]
        if not queue:
            return {"content": ""} if kind == "agent" else {"content": CHAT_DEFAULT if kind == "chat" else ANSWER_DEFAULT}
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        item = item(body) if callable(item) else item
        if isinstance(item, Exception):
            raise item
        return message(item)
