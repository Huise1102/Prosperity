"""Agent 循环（本期=单轮直通）。M3 在这里换成 ReAct 多轮，上层 API 不变。"""

from __future__ import annotations

from typing import AsyncIterator

from ..core.config import ModelConfig
from ..core.events import Event
from ..core.types import ChatMessage, ChatOptions
from ..providers import get_provider
from .context import trim


def build_options(cfg: ModelConfig) -> ChatOptions:
    return ChatOptions(
        temperature=cfg.temperature,
        max_tokens=cfg.max_tokens,
        thinking=cfg.thinking,
        context_window=cfg.context_window,
        extra_body=dict(cfg.extra_body),
        keep_alive=cfg.keep_alive,
    )


async def run_turn(cfg: ModelConfig, messages: list[ChatMessage]) -> AsyncIterator[Event]:
    """一次用户输入 → 一串事件。工具循环、最大轮数等都在 M3 长在这里。"""
    provider = get_provider(cfg)
    opts = build_options(cfg)
    prompt = trim(messages, cfg.context_window, cfg.max_tokens)
    async for event in provider.chat_stream(prompt, opts):
        yield event
