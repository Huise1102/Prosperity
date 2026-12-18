"""聊天主端点：POST /api/chat → SSE 事件流。"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agent import approvals, compact, mentions, skills
from ..agent.loop import run_turn
from ..core.config import ConfigError, load_settings
from ..core.events import (
    SSE_HEADERS,
    End,
    ErrorEvent,
    Event,
    PING,
    ReasoningDelta,
    Start,
    TextDelta,
    TextReset,
    ToolCall,
    ToolResult,
    Usage,
    encode,
)
from ..core.types import ChatMessage
from ..store.db import get_store

router = APIRouter()

# run_id → 取消信号（前端断开连接也会取消，这里只是显式兜底）
_cancels: dict[str, asyncio.Event] = {}

MD_PATH_RE = re.compile(r"[\w\u4e00-\u9fff./\\-]+\.md\b")
SIZE_WORDS = ("字号", "字体", "字体大小", "加大", "放大", "缩小", "改小", "改大")
MD_SIZE_NOTICE = (
    "【Markdown 能力约束】目标文件是 Markdown（.md），它没有字号、字体、颜色属性。\n"
    "用户说「标题加大一个字号」时，唯一等价操作是提升标题层级（## → #）；「缩小」则相反。\n"
    "如果标题已经是 #，不能再放大，应直接说明并建议加粗或调整层级结构。\n"
    "严禁把 # 改成 ## 当作「加大」——那是变小；也不要用文字说明代替真实改动。"
)


def _markdown_size_notice(text: str, history: list[dict]) -> str:
    """当前消息在调字号、且最近上下文出现过 .md 文件时，注入 Markdown 能力约束。"""
    if not any(w in text for w in SIZE_WORDS):
        return ""
    recent = [text] + [m.get("content") or "" for m in history[-6:]]
    return MD_SIZE_NOTICE if any(MD_PATH_RE.search(t) for t in recent) else ""


class ChatRequest(BaseModel):
    input: str = Field(min_length=1, max_length=20000)
    session_id: str | None = None
    model_id: str | None = None
    # 权限来自设置页（localStorage），随请求带上来；后端据此决定暴露哪些工具
    permission: Literal["readonly", "workspace", "full"] = "workspace"
    # 设置页「技能」里勾选的技能 id；无效 id 忽略，内容由后端从文件读取
    skills: list[str] = Field(default_factory=list)


@router.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    settings = load_settings()
    try:
        cfg = settings.get(req.model_id or settings.default_model_id)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = get_store()
    session_id = req.session_id
    if not session_id or store.get_session(session_id) is None:
        session_id = store.create_session(req.input[:40], cfg.id)["id"]
    else:
        store.touch_session(session_id)

    history = store.messages(session_id)
    store.add_message(session_id, "user", req.input, model_id=cfg.id)

    # P1：已有摘要时只回放摘要之后的消息；接近预算时把更早的历史压成摘要并落库。
    # 失败时 maybe_compact 会原样返回，本轮照常进行（trim 仍会兜底）。
    saved = store.get_summary(session_id)
    summary_text = saved["content"] if saved else ""
    if saved:
        history = [m for m in history if m["id"] > saved["upto_id"]]
    history, summary_text, new_upto = await compact.maybe_compact(
        cfg, history, previous=summary_text
    )
    if new_upto:
        try:
            store.save_summary(session_id, new_upto, summary_text)
        except Exception:
            pass

    # @ 引用：把文件内容作为一条 system 注入，只影响本次请求（不落库）
    context_block, context_files = mentions.build(req.input)

    messages: list[ChatMessage] = []
    if cfg.system_prompt:
        messages.append(ChatMessage(role="system", content=cfg.system_prompt))
    # 开了工具的模型，注入「联网核实」铁律：实时信息必须查、追问也要重新核实，
    # 避免模型用训练记忆或上轮旧结论编造（尤其天气/新闻/股价这类时效性内容）。
    if cfg.tools:
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "你拥有联网工具（search 检索 + fetch 抓取网页正文）。铁律：\n"
                    "1. 天气、新闻、股价、实时事件、最新数据等时效性内容，必须用 search/fetch "
                    "联网核实后再回答，禁止凭训练记忆或猜测编造。\n"
                    "2. 用户追问（如「那今天下雪吗」「换成 X 城市呢」）时，关键参数变了就重新 "
                    "search/fetch 核实，不要沿用上一轮的旧结论。\n"
                    "3. 拿到的数据要和用户问的城市、时间严格对齐；若发现不一致，先纠正再回答。\n"
                    "4. 多主题并行时，优先承接用户最近一个未完成的任务；"
                    "「给我结果」这类指代不明的追问，先判断最近的任务，确实无法判断就先反问。"
                ),
            )
        )
        # 改动契约：只做被要求的修改、保留未授权属性、执行后验证。
        # 这段不是「建议」，是判定失败的硬条件（对应实测里 +0 −0 却宣称已完成的案例）。
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【文件与改动铁律】违反任一条都算失败，\n"
                    "1. 只改用户点名的属性。没点名的（字号、标题层级、颜色、其他段落）一律不动。\n"
                    "2. 改文件前必须先 read_file 取当前真实内容。不许拿上一轮的记忆、也不许拿"
                    "自己总结里的文字去匹配 old；匹配不上就重读，不要猜。\n"
                    "3. 工具返回「+0 −0」「内容与要写入的一致」「找不到这段文本」都等于这次修改失败。"
                    "此时禁止说「已完成/已生效」，必须换做法，或如实告诉用户没做成。\n"
                    "4. 目标属性在该文件格式里表达不了时（例如 .md 里没有字号/字体/颜色，"
                    "只有标题层级 `#` 和加粗 `**`），先说明「这个文件里表达不了」，"
                    "给 1-2 个可选项让用户选，不许用近似改动顶替。\n"
                    "5. 改完必须读工具返回的「校验：…」行，确认目标属性确实变了再回复用户。"
                    "校验里出现「有标题不再是标题」= 你改坏了，必须改回来。"
                    "Markdown 里给标题加粗要写成 `# **标题文字**`（`#` 留在行首），"
                    "写成 `**# 标题**` 会让这行不再是标题。\n"
                    "6. 不许用「请稍等/我马上改」这类没有工具调用的空承诺结束一轮；"
                    "要么给出结果，要么说明还缺什么。\n"
                    "7. 单纯的文字改写/替换任务不要调用任何文件工具，也不要先重复原文；"
                    "只输出改写后的最终结果。"
                ),
            )
        )
        md_notice = _markdown_size_notice(req.input, history)
        if md_notice:
            messages.append(ChatMessage(role="system", content=md_notice))
    if summary_text:
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【更早对话的压缩摘要（原文已省略）】\n" + summary_text +
                    "\n摘要可能不完整，涉及文件内容或具体改动时仍要 read_file 核实。"
                ),
            )
        )
    for m in history:
        messages.append(ChatMessage(role=m["role"], content=m["content"]))
    # 工具轨迹回放：历史里只有 user/assistant 文本，模型跨轮次会「记得自己改过」
    # 却拿不出任何证据。注回最近几条工具摘要，让「已做过什么」在下一轮可见。
    if cfg.tools:
        logs = store.tool_logs(session_id, 8)
        if logs:
            lines = [
                f"- {lg['name']}({lg['args']}) → {'ok' if lg['ok'] else '失败'}：{lg['result']}"
                for lg in logs
            ]
            messages.append(
                ChatMessage(
                    role="system",
                    content=(
                        "【本会话近期工具记录（只是摘要，不代表文件此刻的状态）】\n"
                        + "\n".join(lines)
                        + "\n要改文件前仍必须 read_file 确认当前内容；这里写着「已修改」"
                        "也不能替代写后校验。"
                    ),
                )
            )
    # 技能：设置页勾选的长期指令，只影响本次请求（与 @ 引用一样不落库）
    skill_block = skills.build_block(req.skills)
    if skill_block:
        messages.append(ChatMessage(role="system", content=skill_block))
    if context_block:
        messages.append(ChatMessage(role="system", content=context_block))
    messages.append(ChatMessage(role="user", content=req.input))

    run_id = f"r_{uuid.uuid4().hex[:10]}"
    cancel = asyncio.Event()
    _cancels[run_id] = cancel

    async def generator():
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage = Usage()
        finish = "stop"
        error_text = ""
        session_out = session_id
        pending_calls: dict[str, tuple[str, str]] = {}

        yield encode(Start(run_id=run_id, model_id=cfg.id, model=cfg.model))
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def emit(ev: Event) -> None:
            """旁路事件（审批请求）：泵在被工具阻塞时也能立刻把事件推到客户端。"""
            await queue.put(ev)

        async def pump() -> None:
            try:
                async for item in run_turn(
                    cfg,
                    messages,
                    session_id=session_out,
                    run_id=run_id,
                    permission=req.permission,
                    emit=emit,
                ):
                    await queue.put(item)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 兜底：任何异常都翻成事件，不污染 SSE 连接
                await queue.put(ErrorEvent(code="internal", message="内部错误", detail=repr(exc)))
            finally:
                await queue.put(None)

        task = asyncio.create_task(pump())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # 没有新事件时也要尊重取消：审批挂起时不会有任何事件
                    if cancel.is_set():
                        finish = "aborted"
                        yield encode(End(reason="aborted"))
                        break
                    yield PING
                    continue

                if event is None:
                    break

                if cancel.is_set():
                    finish = "aborted"
                    yield encode(End(reason="aborted"))
                    break

                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                elif isinstance(event, TextReset):
                    text_parts.clear()      # 守卫触发重答：已流出的旧文本不算最终结果
                elif isinstance(event, ReasoningDelta):
                    reasoning_parts.append(event.text)
                elif isinstance(event, Usage):
                    usage = event
                elif isinstance(event, ToolCall):
                    pending_calls[event.id] = (event.name, event.args or "")
                elif isinstance(event, ToolResult):
                    name, args = pending_calls.pop(event.id, ("?", ""))
                    try:
                        store.add_tool_log(
                            session_out, run_id, name, args, event.content or "", event.ok
                        )
                    except Exception:
                        pass          # 记轨迹失败不能影响这次回答
                elif isinstance(event, End):
                    finish = event.reason
                elif isinstance(event, ErrorEvent):
                    finish = "error"
                    error_text = f"{event.message} {event.detail}".strip()

                yield encode(event)
                if isinstance(event, (End, ErrorEvent)):
                    break
        finally:
            task.cancel()
            approvals.cancel_run(run_id)      # 挂起的审批按拒绝收掉，别让协程悬着
            _cancels.pop(run_id, None)
            # 落库用同步 sqlite，很快；客户端中途断开也要把已有内容存下来
            try:
                text = "".join(text_parts)
                reasoning = "".join(reasoning_parts)
                if text or reasoning:
                    store.add_message(session_out, "assistant", text, reasoning, cfg.id)
                store.add_run(
                    session_out,
                    cfg.id,
                    usage.ttft_ms,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    finish,
                    error_text,
                )
            except Exception:
                pass

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            **SSE_HEADERS,
            "X-Run-Id": run_id,
            "X-Session-Id": session_id,
            # 这次实际注入了哪些文件（ASCII 安全，前端以后要展示也能直接用）
            "X-Context-Files": json.dumps(context_files) if context_files else "[]",
        },
    )


@router.post("/chat/{run_id}/cancel")
async def cancel(run_id: str) -> dict:
    event = _cancels.get(run_id)
    if not event:
        return {"ok": False, "detail": "run 不存在或已结束"}
    event.set()
    return {"ok": True}


@router.get("/runs")
async def runs(limit: int = 50) -> dict:
    return {"runs": get_store().recent_runs(limit)}
