"""上下文预算：按 token 估算裁剪历史，system 永不裁、不留半个 tool 对。"""

from __future__ import annotations

from ..core.types import ChatMessage

TOOL_OVERHEAD = 400   # 系统提示 + 工具定义的粗略占用
# 工具结果清理（Anthropic tool-result clearing / SWE-agent history processor 的做法）：
# 只保留最近 N 条工具输出的原文，更早的换成占位符。
# N 取 1：只有「最后一次调用的结果」是模型当下还要对着回答的；
# 更早的（包括上一轮的搜索结果、正文）都可以按需重取，占位符里写明了这一点。
MASK_KEEP = 1
MASK_MIN_CHARS = 400
# 这几类工具的输出被清掉后，模型最容易凭记忆断言「改过了」，需要额外警告
FILE_TOOLS = {"read_file", "write_file", "edit_file", "list_dir", "run_shell"}


def mask_observations(messages: list[ChatMessage]) -> tuple[list[ChatMessage], list[str]]:
    """把较早的工具输出替换成占位符，返回 (新列表, 被掩码的工具名)。

    只动 tool 消息的 content，保留 name / tool_call_id 与 assistant 的 tool_calls，
    因此 call/result 仍然成对，不会让上游 400。
    """
    tool_idx = [i for i, m in enumerate(messages) if m.role == "tool"]
    cutoff = len(tool_idx) - MASK_KEEP
    if cutoff <= 0:
        return messages, []
    out = list(messages)
    masked: list[str] = []
    for i in tool_idx[:cutoff]:
        msg = out[i]
        if len(msg.content) <= MASK_MIN_CHARS:
            continue
        out[i] = ChatMessage(
            role="tool",
            content=(
                f"（工具输出已省略：{msg.name or 'tool'}，原 {len(msg.content)} 字符。"
                "需要原文请重新调用工具，不要凭这条占位符推断内容。）"
            ),
            name=msg.name,
            tool_call_id=msg.tool_call_id,
        )
        masked.append(msg.name or "tool")
    return out, masked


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

    # P0：先做工具结果清理，把较早的大块工具输出换成占位符，再判断是否需要整轮丢弃
    messages, masked = mask_observations(messages)

    system = [m for m in messages if m.role == "system"]
    convo = [m for m in messages if m.role != "system"]

    turns: list[list[ChatMessage]] = []
    for msg in convo:
        if msg.role == "user" or not turns:
            turns.append([msg])
        else:
            turns[-1].append(msg)

    used = messages_tokens(system)
    dropped = 0
    while len(turns) > 1 and used + messages_tokens([m for t in turns for m in t]) > budget:
        turns.pop(0)
        dropped += 1

    out = list(system)
    if masked or dropped:
        # 被裁剪后模型手里没有旧证据，很容易凭"上一轮我记得改过了"直接输出。
        # 只有丢过文件类输出或整轮对话时才要求重新取证；纯网络类输出被清，
        # 提示「需要就重新调用工具」即可，免得无关任务也被要求 read_file。
        reasons: list[str] = []
        if masked:
            reasons.append(f"更早的 {len(masked)} 条工具输出已换成占位符，原文不再可见")
        if dropped:
            reasons.append(f"更早的 {dropped} 轮对话已被裁剪")
        lost_files = dropped > 0 or bool(FILE_TOOLS & set(masked))
        if lost_files:
            tail = (
                "你不再拥有那些内容，涉及文件内容或已做过的改动，"
                "动手前必须先用 read_file 取当前真实内容，禁止凭记忆断言「已完成」。）"
            )
        else:
            tail = "需要原文就重新调用对应工具，不要凭占位符推断内容。）"
        note = "（上下文提示：" + "；".join(reasons) + "。" + tail
        # 并进第一条 system，而不是新插一条：保持「system 之后必是 user」的顺序，
        # 否则部分后端会因开头的 system 连排而报错。
        if out:
            out[0] = ChatMessage(role="system", content=out[0].content + "\n\n" + note)
        else:
            out.append(ChatMessage(role="system", content=note))
    return out + [m for t in turns for m in t]


def near_limit(messages: list[ChatMessage], context_window: int, max_tokens: int) -> bool:
    budget = max(int(context_window * 0.9) - max_tokens - TOOL_OVERHEAD, 512)
    return messages_tokens(messages) > budget * 0.8
