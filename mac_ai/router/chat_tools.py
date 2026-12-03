"""chat_reply：本機不聊天（ADR 0037）。本機規劃選了它代表這段需要回話，由 slow_path.needs_cloud 升級到雲端；這裡不呼叫任何模型。"""

NEED_CLOUD_REPLY = "💬 這段需要雲端回話"


def chat_reply() -> str:
    """只是標記：這一步需要雲端回話（slow_path.needs_cloud 看本機選了 chat_reply 就升級）。沒有副作用、不呼叫模型"""
    return NEED_CLOUD_REPLY
