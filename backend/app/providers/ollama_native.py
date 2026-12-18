"""Ollama 原生协议（NDJSON 流）。

为什么不用 Ollama 的 /v1 兼容层：num_ctx 传不进去，长对话会在默认 2048/4096 处
静默丢历史，这是最难查的一类 bug。原生 /api/chat 没有这个问题。
"""

from __future__ import annotations

import json
import time
from typing import AsyncIterator

import httpx

from ..core.errors import Fault, from_httpx, parse_ollama_error
from ..core.events import (
    End,
    ErrorEvent,
    Event,
    ReasoningDelta,
    TextDelta,
    ToolCall,
    Usage,
)
from ..core.types import ChatMessage, ChatOptions
from .base import Health, Provider


class OllamaNativeProvider(Provider):
    async def health(self) -> Health:
        base = self.cfg.base_url.rstrip("/")
        t0 = time.perf_counter()
        try:
            resp = await self.client.get(f"{base}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            names = [m.get("name") or m.get("model") or "" for m in data.get("models") or []]
            return Health(
                ok=True,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                models=[n for n in names if n],
            )
        except httpx.HTTPError as exc:
            fault = from_httpx(exc, self.label)
            return Health(
                ok=False,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                models=[],
                detail=f"{fault.message} · {fault.hint}",
            )

    async def chat_stream(
        self, messages: list[ChatMessage], opts: ChatOptions
    ) -> AsyncIterator[Event]:
        base = self.cfg.base_url.rstrip("/")
        payload = {
            "model": self.cfg.model,
            "messages": [m.to_ollama() for m in messages],
            "stream": True,
            "options": {
                "num_ctx": opts.context_window,          # ← 只有原生协议能带
                "temperature": opts.temperature,
                "num_predict": opts.max_tokens,
            },
            "keep_alive": opts.keep_alive or self.cfg.keep_alive,
        }
        # Ollama 原生协议也认 OpenAI 形状的 tools（0.3+）
        if opts.tools:
            payload["tools"] = opts.tools

        t0 = time.perf_counter()
        ttft_ms = 0
        finish = "stop"
        try:
            async with self.client.stream("POST", f"{base}/api/chat", json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    yield ErrorEvent(
                        code="upstream_http",
                        message=f"{self.label} 返回 HTTP {resp.status_code}",
                        detail=parse_ollama_error(body)[:600],
                        hint="模型名写错是最常见原因；用 ollama list 核对",
                    )
                    return

                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)          # NDJSON：一行一个完整 JSON
                    except json.JSONDecodeError:
                        continue
                    if obj.get("error"):
                        yield ErrorEvent(
                            code="upstream_error",
                            message=f"{self.label} 报错",
                            detail=str(obj["error"])[:600],
                        )
                        return

                    msg = obj.get("message") or {}
                    thinking = msg.get("thinking")
                    if thinking:
                        if not ttft_ms:
                            ttft_ms = int((time.perf_counter() - t0) * 1000)
                        yield ReasoningDelta(thinking)
                    content = msg.get("content")
                    if content:
                        if not ttft_ms:
                            ttft_ms = int((time.perf_counter() - t0) * 1000)
                        yield TextDelta(content)
                    for tc in msg.get("tool_calls") or []:
                        fn = tc.get("function") or {}
                        yield ToolCall(
                            id=tc.get("id") or "",
                            name=fn.get("name") or "",
                            args=json.dumps(fn.get("arguments") or {}, ensure_ascii=False),
                        )

                    if obj.get("done"):
                        finish = obj.get("done_reason") or "stop"
                        yield Usage(
                            prompt_tokens=int(obj.get("prompt_eval_count") or 0),
                            completion_tokens=int(obj.get("eval_count") or 0),
                            ttft_ms=ttft_ms,
                        )
                        break
        except Fault as exc:
            yield ErrorEvent(exc.code, exc.message, exc.detail, exc.hint)
            return
        except httpx.HTTPError as exc:
            fault = from_httpx(exc, self.label)
            yield ErrorEvent(fault.code, fault.message, fault.detail, fault.hint)
            return

        yield End(reason=finish, elapsed_ms=int((time.perf_counter() - t0) * 1000))
