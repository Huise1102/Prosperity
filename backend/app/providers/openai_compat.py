"""OpenAI 兼容协议（SSE 流）：AutoDL vLLM / DeepSeek / OpenAI 共用一套。"""

from __future__ import annotations

import json
import time
from typing import AsyncIterator

import httpx

from ..core.errors import from_httpx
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
from .think_split import ThinkSplitter


class OpenAICompatProvider(Provider):
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.cfg.api_key or 'EMPTY'}"}

    async def health(self) -> Health:
        base = self.cfg.base_url.rstrip("/")
        t0 = time.perf_counter()
        try:
            resp = await self.client.get(f"{base}/models", headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            ids: list[str] = []
            max_len: int | None = None
            for m in data.get("data") or []:
                mid = m.get("id")
                if mid:
                    ids.append(mid)
                if m.get("max_model_len"):
                    max_len = int(m["max_model_len"])
            return Health(
                ok=True,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                models=ids,
                max_model_len=max_len,
            )
        except httpx.HTTPError as exc:
            fault = from_httpx(exc, self.label)
            return Health(
                ok=False,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=f"{fault.message} · {fault.hint}",
            )

    async def chat_stream(
        self, messages: list[ChatMessage], opts: ChatOptions
    ) -> AsyncIterator[Event]:
        base = self.cfg.base_url.rstrip("/")
        payload: dict = {
            "model": self.cfg.model,
            "messages": [m.to_openai() for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},   # 拿 usage；非流式时必须删掉
            "temperature": opts.temperature,
            "max_tokens": opts.max_tokens,
        }
        # vLLM 私有参数（chat_template_kwargs 等）走透传，不污染内部模型
        if opts.extra_body:
            payload.update(opts.extra_body)
        if opts.tools:
            payload["tools"] = opts.tools

        splitter = ThinkSplitter()
        pending_tools: dict[int, dict[str, str]] = {}
        finish = "stop"
        ttft_ms = 0
        usage: Usage | None = None

        t0 = time.perf_counter()
        try:
            async with self.client.stream(
                "POST", f"{base}/chat/completions", json=payload, headers=self._headers()
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    yield ErrorEvent(
                        code="upstream_http",
                        message=f"{self.label} 返回 HTTP {resp.status_code}",
                        detail=body[:600],
                        hint="看 detail 原文：模型名不存在 / 长度超限 / 参数不被支持",
                    )
                    return

                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        continue            # 注释行、event: 行、心跳
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue

                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}

                        reasoning = delta.get("reasoning_content")
                        if reasoning:
                            if not ttft_ms:
                                ttft_ms = int((time.perf_counter() - t0) * 1000)
                            yield ReasoningDelta(reasoning)

                        content = delta.get("content")
                        if content:
                            if not ttft_ms:
                                ttft_ms = int((time.perf_counter() - t0) * 1000)
                            for kind, seg in splitter.feed(content):
                                yield ReasoningDelta(seg) if kind == "reasoning" else TextDelta(seg)

                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index") or 0)
                            slot = pending_tools.setdefault(idx, {"id": "", "name": "", "args": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["args"] += fn["arguments"]   # 必须按 index 累积

                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]

                    if chunk.get("usage"):
                        u = chunk["usage"]
                        usage = Usage(
                            prompt_tokens=int(u.get("prompt_tokens") or 0),
                            completion_tokens=int(u.get("completion_tokens") or 0),
                            ttft_ms=ttft_ms,
                        )
        except httpx.HTTPError as exc:
            fault = from_httpx(exc, self.label)
            yield ErrorEvent(fault.code, fault.message, fault.detail, fault.hint)
            return

        for kind, seg in splitter.flush():
            yield ReasoningDelta(seg) if kind == "reasoning" else TextDelta(seg)

        for idx in sorted(pending_tools):
            slot = pending_tools[idx]
            if slot["name"] or slot["args"]:
                yield ToolCall(id=slot["id"], name=slot["name"], args=slot["args"])

        if usage:
            yield usage
        else:
            yield Usage(ttft_ms=ttft_ms)
        yield End(reason=finish, elapsed_ms=int((time.perf_counter() - t0) * 1000))
