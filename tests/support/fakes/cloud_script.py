"""假雲端的劇本（計畫 §10.1 ScriptedCloud 的精簡版）：依 system 分流，各自一個佇列，當成 cloud fixture 的 reply。

    cloud.reply = script = Script(agent=[[tc("set_system_volume", {"level": 30})]], chat=["哼，交給本座"])
    out = r.process_voice_command("...")   # 前景：Agent 線先啟動任務、再呼叫 Chat（opening／reply_check）
    runner.run(); runner.narrate()          # 背景：Agent 規劃、執行、旁白
    script.bodies["agent"]                  # 依序記下每一種請求的 body

分流：AGENT_SYSTEM_PROMPT → agent、CHAT_SYSTEM_PROMPT → chat（前景與旁白）、其餘（web_answer 回答那次用 CLOUD_SYSTEM_PROMPT）→ answer。
佇列的每一項：tool_call 清單 → {"tool_calls": [...]}；字串 → {"content": 字串}；dict 原樣；Exception 拋出；callable(body) 先呼叫。
佇列用完：agent 回空計畫（EMPTY）、chat 回 CHAT_DEFAULT、answer 回 ANSWER_DEFAULT。

TurnCloud：照案例（support.corpus 的 Turn）回話的劇本雲端，主測試與混合劇本共用。"""
from mac_ai.router.chat import companion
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


def scene_of(body) -> str:
    user = body["messages"][1]["content"]
    return next(k for k, v in companion.SCENES.items() if v.split("{")[0] in user)


class TurnCloud:
    """劇本雲端：Agent 依啟動那一句（user 訊息第一段）回案例 agent 欄的計畫（第 1 次、第二關、重新規劃依序）；
    Chat 依場景回目前這一輪（at；沒有就往前找）的 chat 欄；before[場景] 在回傳前先跑（例如先讓背景跑完）。
    misses 記下劇本沒有的請求（測試收尾要是空的）"""
    def __init__(self, turns):
        self.turns = list(turns)
        self.plans = {}
        for t in self.turns:
            if t.agent:
                self.plans.setdefault(t.pre.slow, []).extend(t.agent)
        self.at = 0
        self.bodies = {"agent": [], "chat": [], "answer": []}
        self.scenes, self.misses, self.before = [], [], {}

    def __call__(self, body):
        kind = Script.kind(body)
        self.bodies[kind].append(body)
        if kind == "agent":
            key = body["messages"][1]["content"].split("\n\n", 1)[0]
            if key not in self.plans:
                self.misses.append(("agent", key))
            plans = self.plans.get(key)
            return message(plans.pop(0)) if plans else {"content": ""}  # 用完＝空計畫
        if kind == "answer":
            self.misses.append(("answer", body))
            return {"content": "劇本沒有"}
        scene = scene_of(body)
        self.scenes.append((self.turns[self.at].id, scene))
        if scene in self.before:
            self.before.pop(scene)()
        text = next((t.chat[scene] for t in reversed(self.turns[:self.at + 1]) if scene in t.chat), None)
        if text is None:
            self.misses.append((self.turns[self.at].id, scene))
            return {"content": "劇本沒有這句"}
        return {"content": text}
