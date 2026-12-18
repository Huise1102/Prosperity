"""Agent 循环：M3 = ReAct 最小闭环。

一次用户输入 → 最多 max_steps 次上游请求。模型每轮要么直接回答（没有 tool_calls），
要么给出若干 tool_calls；后者被执行、结果回填成 tool 消息，再请求一轮。

边界约定（上层 API 与前端事件协议都不变）：
- `usage` 跨步累加，只在最后发一次（前端一条消息只显示一次用量）；
- `end` 也只在最后发一次，步数用尽时 reason = `tool_limit`；
- 任何一步出错就停下并结束，不带着残缺历史继续请求。
- 写工具跑完会补一条 `change` 事件（diff 摘要），前端据此在卡片上挂「+N −M」。
"""

from __future__ import annotations

import difflib
import time
from typing import AsyncIterator, Awaitable, Callable

from ..core.config import ModelConfig
from ..core.events import (
    Change,
    End,
    ErrorEvent,
    Event,
    TextDelta,
    TextReset,
    ToolCall,
    ToolResult,
    Usage,
)
from ..core.types import ChatMessage, ChatOptions
from ..providers import get_provider
from . import tools
from .context import trim


EDIT_INTENT_WORDS = (
    "改", "修", "替换", "加粗", "去掉", "删除", "放大", "缩小", "调大", "调小",
    "改大", "改小", "重命名", "补上", "加上", "插入", "换成", "统一", "格式化",
)
REALTIME_WORDS = (
    "天气", "气温", "温度", "下雨", "下雪", "降雨", "空气质量",
    "股价", "汇率", "实时", "新闻", "考试时间", "报名时间", "分数线",
)
# 实时信息只 search 不 fetch，模型就只能拿到标题和链接，最后必然给链接或编数字。
# 这道闸在整轮结束时兜一次：没有成功抓过正文，就强制再跑一轮。
WEATHER_NUDGE = (
    "【系统检查】用户问的是实时信息（天气/新闻/股价等），但这一轮没有成功调用 fetch "
    "获取网页正文，你的回答没有可验证来源。\n"
    "现在必须这么做：\n"
    "1) 用 search 找到权威来源；\n"
    "2) 用 fetch 打开至少一个结果页，拿到正文里的具体数据；\n"
    "3) 只依据正文回答。\n"
    "如果 fetch 失败或正文没有数据，就直接说明「无法获取实时数据」，"
    "禁止给温度、湿度、价格等具体数字，也不要用链接列表代替回答。"
)
# 用户重复追问时，模型经常原样重复上一轮答案。重复一次就要求换策略，
# 避免四轮都是同一份链接。
REPEAT_NUDGE = (
    "【系统检查】你这次的回答与上一轮几乎相同，用户重复提问说明问题没有被解决。\n"
    "不要重复原答案：换检索词、换工具（search → fetch）、"
    "或明确说明你拿不到数据的原因和限制。"
)
# 弱模型最常见的失败不是改错，而是「只把结果写在回复里，文件一个字节没动」。
# 这道闸在整轮结束时兜一次：有改动意图但没有任何写工具成功 → 追加一轮强制纠正。
EDIT_NUDGE = (
    "【系统检查】这一轮用户要求的是改动文件，但你从头到尾没有成功执行任何写工具"
    "（write_file / edit_file），文件没有被修改。只在回复里贴「修改后的内容」不算完成。\n"
    "现在必须这么做：\n"
    "1) 先用 read_file 读出目标文件的当前内容（不要凭记忆或凭之前注入的片段）；\n"
    "2) 用 edit_file 真正落盘（old 必须与原文逐字符一致、且唯一命中）；\n"
    "3) 读工具返回的「校验：…」行，确认目标属性真的变了再说完成。\n"
    "如果这个改动在文件格式里表达不了，就直接说明「表达不了」并给出可选方案，"
    "不许再输出一段假称已修改的文本。"
)


def _wants_edit(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是否在要求改动文件。"""
    for msg in reversed(history):
        if msg.role != "user":
            continue
        return any(w in msg.content for w in EDIT_INTENT_WORDS)
    return False


def _wants_realtime(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是否在问实时信息。"""
    for msg in reversed(history):
        if msg.role != "user":
            continue
        return any(w in msg.content for w in REALTIME_WORDS)
    return False


def _is_repeat(history: list[ChatMessage], said: str) -> bool:
    """当前回答是否与上一条 assistant 回答高度相似（重复即视为没解决问题）。"""
    if len(said) < 40:
        return False
    for msg in reversed(history):
        if msg.role == "assistant" and msg.content.strip():
            return difflib.SequenceMatcher(
                None, msg.content.strip(), said
            ).ratio() >= 0.72
    return False


def build_options(cfg: ModelConfig, permission: str = "workspace") -> ChatOptions:
    opts = ChatOptions(
        temperature=cfg.temperature,
        max_tokens=cfg.max_tokens,
        thinking=cfg.thinking,
        context_window=cfg.context_window,
        extra_body=dict(cfg.extra_body),
        keep_alive=cfg.keep_alive,
    )
    # 只有显式开启且确有注册工具时才下发，避免给不支持的后端塞未知字段
    # 只读权限下 schemas() 自己会把写工具滤掉
    if cfg.tools and tools.names():
        opts.tools = tools.schemas(permission)
    return opts


def _assistant_turn(text: str, calls: list[tuple[str, ToolCall]]) -> ChatMessage:
    return ChatMessage(
        role="assistant",
        content=text,
        tool_calls=[
            {
                "id": cid,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.args or "{}"},
            }
            for cid, tc in calls
        ],
    )


async def run_turn(
    cfg: ModelConfig,
    messages: list[ChatMessage],
    *,
    session_id: str = "",
    run_id: str = "",
    permission: str = "workspace",
    emit: Callable[[Event], Awaitable[None]] | None = None,
) -> AsyncIterator[Event]:
    """一次用户输入 → 一串事件。工具循环、最大轮数都在这里。"""
    provider = get_provider(cfg)
    opts = build_options(cfg, permission)
    history = list(messages)
    # 写工具的会话/运行/权限上下文：改动记录与权限判断都从这里取
    # interactive：有 SSE 连接才算交互式，写盘前才会弹审批（无头跑不给它挂起的机会）
    token = tools.set_context(
        session_id=session_id,
        run_id=run_id,
        permission=permission,
        changes=[],
        interactive=emit is not None,
        emit=emit,
    )

    started = time.perf_counter()
    total = Usage()
    finish = "stop"
    wrote = False        # 本轮有没有写工具真正成功
    fetched = False      # 本轮有没有成功抓到网页正文
    nudged = 0           # 强制纠正轮已用次数（只兜一次，避免死循环）
    weather_nudged = 0   # 实时信息强制取证已用次数
    repeat_nudged = 0    # 重复回答纠正已用次数
    step = 0

    while step < cfg.max_steps:
        step += 1
        prompt = trim(history, cfg.context_window, cfg.max_tokens)
        text_parts: list[str] = []
        calls: list[tuple[str, ToolCall]] = []
        failed = False

        async for ev in provider.chat_stream(prompt, opts):
            if isinstance(ev, End):
                finish = ev.reason            # 先记下，循环结束后统一发
            elif isinstance(ev, Usage):
                total.prompt_tokens += ev.prompt_tokens
                total.completion_tokens += ev.completion_tokens
                if not total.ttft_ms:
                    total.ttft_ms = ev.ttft_ms
            else:
                if isinstance(ev, TextDelta):
                    text_parts.append(ev.text)
                elif isinstance(ev, ToolCall):
                    # Ollama 有时不给 id；补一个稳定的本地 id，保证 call/result 对得上
                    calls.append((ev.id or f"call_{step}_{len(calls)}", ev))
                elif isinstance(ev, ErrorEvent):
                    failed = True
                    finish = "error"
                yield ev

        if failed or finish == "length":
            break
        if not calls:
            said = "".join(text_parts).strip()
            # 意图闸：说了要改文件，却一个写工具都没成功 → 追加一次强制纠正轮。
            # 这一步是 harness 的兜底，不依赖模型自觉（弱模型几乎必然踩这个坑）。
            if cfg.tools and not wrote and nudged == 0 and _wants_edit(history):
                nudged += 1
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="edit")
                history.append(ChatMessage(role="system", content=EDIT_NUDGE))
                continue
            # 实时信息闸：没有成功 fetch 过正文就结束 → 强制再取证一轮。
            if cfg.tools and weather_nudged == 0 and _wants_realtime(history) and not fetched:
                weather_nudged += 1
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="realtime")
                history.append(ChatMessage(role="system", content=WEATHER_NUDGE))
                continue
            # 重复回答闸：和上一轮几乎一样 → 要求换策略，不要原样复读。
            if repeat_nudged == 0 and said and _is_repeat(history, said):
                repeat_nudged += 1
                history.append(ChatMessage(role="assistant", content=said))
                yield TextReset(reason="repeat")
                history.append(ChatMessage(role="system", content=REPEAT_NUDGE))
                continue
            break

        last_step = step >= cfg.max_steps
        history.append(_assistant_turn("".join(text_parts), calls))
        for cid, tc in calls:
            tools.set_call(cid)
            ok, out = await tools.call(tc.name, tc.args)
            if ok and tc.name in tools.WRITE_TOOLS:
                wrote = True
            if ok and tc.name == "fetch":
                fetched = True
            yield ToolResult(id=cid, ok=ok, content=out)
            # 写盘工具：把这次改动摘要发出去，前端才知道该刷新哪一块
            for ch in tools.drain_changes():
                yield Change(
                    id=ch["id"],
                    call_id=cid,
                    path=ch["path"],
                    tool=ch["tool"],
                    added=ch["added"],
                    removed=ch["removed"],
                    created=ch["created"],
                )
            history.append(
                ChatMessage(role="tool", content=out, name=tc.name, tool_call_id=cid)
            )
        if last_step:
            # 最后一步也把工具跑完再收：否则前端会留下一条只有调用、没有结果的卡片
            finish = "tool_limit"
            break

    tools.reset_context(token)
    if finish != "error":
        yield total                               # 出错时 token 数不可信，干脆不发
    yield End(reason=finish, elapsed_ms=int((time.perf_counter() - started) * 1000))
