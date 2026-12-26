"""chat_reply：本機不聊天（ADR 0037），這裡不呼叫任何模型。"""

NEED_CLOUD_REPLY = "💬 這段需要雲端回話"


def chat_reply() -> str:
    """只是標記：這一步需要雲端回話。沒有副作用、不呼叫模型"""
    return NEED_CLOUD_REPLY
