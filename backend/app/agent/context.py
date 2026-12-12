"""上下文预算：按 token 估算裁剪历史，system 永不裁、不留半个 tool 对。"""

from __future__ import annotations

from ..core.types import ChatMessage

TOOL_OVERHEAD = 400   # 系统提示 + 工具定义的粗略占用


def estimate_tokens(text: str) -> int:
    """粗估：CJK 按 1 字≈1 token，其余按 4 字符≈1 token，向上取整。"""
    if not text:
        return 0
    cjk = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF:
            cjk += 1
    other = max(len(text) - cjk, 0)
    return cjk + (other + 3) // 4


def messages_tokens(messages: list[ChatMessage]) -> int:
    return sum(estimate_tokens(m.content) + 8 for m in messages)


def trim(messages: list[ChatMessage], context_window: int, max_tokens: int) -> list[ChatMessage]:
    """返回裁剪后的消息列表：system 置首且保留，其余按「整轮」从最老的开始丢。

    按轮丢的原因：逐条丢会产生「user 后面跟 user、assistant 回复悬空」的半截历史，
    部分后端会直接 400 或者答非所问。
    """
    budget = max(int(context_window * 0.9) - max_tokens - TOOL_OVERHEAD, 512)

    system = [m for m in messages if m.role == "system"]
    convo = [m for m in messages if m.role != "system"]

    turns: list[list[ChatMessage]] = []
    for msg in convo:
        if msg.role == "user" or not turns:
            turns.append([msg])
        else:
            turns[-1].append(msg)

    used = messages_tokens(system)
    while len(turns) > 1 and used + messages_tokens([m for t in turns for m in t]) > budget:
        turns.pop(0)

    return system + [m for t in turns for m in t]


def near_limit(messages: list[ChatMessage], context_window: int, max_tokens: int) -> bool:
    budget = max(int(context_window * 0.9) - max_tokens - TOOL_OVERHEAD, 512)
    return messages_tokens(messages) > budget * 0.8
