"""聊天主端点：POST /api/chat → SSE 事件流。"""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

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
    Usage,
    encode,
)
from ..core.types import ChatMessage
from ..store.db import get_store

router = APIRouter()

# run_id → 取消信号（前端断开连接也会取消，这里只是显式兜底）
_cancels: dict[str, asyncio.Event] = {}


class ChatRequest(BaseModel):
    input: str = Field(min_length=1, max_length=20000)
    session_id: str | None = None
    model_id: str | None = None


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

    messages: list[ChatMessage] = []
    if cfg.system_prompt:
        messages.append(ChatMessage(role="system", content=cfg.system_prompt))
    for m in history:
        messages.append(ChatMessage(role=m["role"], content=m["content"]))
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

        yield encode(Start(run_id=run_id, model_id=cfg.id, model=cfg.model))
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def pump() -> None:
            try:
                async for item in run_turn(cfg, messages):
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
                elif isinstance(event, ReasoningDelta):
                    reasoning_parts.append(event.text)
                elif isinstance(event, Usage):
                    usage = event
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
        headers={**SSE_HEADERS, "X-Run-Id": run_id, "X-Session-Id": session_id},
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
