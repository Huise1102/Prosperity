"""Provider 抽象：三后端收敛到两个协议。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx

from ..core.config import ModelConfig
from ..core.events import Event
from ..core.types import ChatMessage, ChatOptions


@dataclass(slots=True)
class Health:
    ok: bool
    latency_ms: int = 0
    models: list[str] = field(default_factory=list)
    detail: str = ""
    max_model_len: int | None = None


class Provider(ABC):
    def __init__(self, cfg: ModelConfig) -> None:
        self.cfg = cfg
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.cfg.timeout, connect=10.0),
                headers={"User-Agent": "prosperity-harness/0.1"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @abstractmethod
    async def health(self) -> Health:
        """探活 + 返回后端实际可用的模型名（用于纠正配置）。"""

    @abstractmethod
    def chat_stream(
        self,
        messages: list[ChatMessage],
        opts: ChatOptions,
    ) -> AsyncIterator[Event]:
        """返回事件流。调用方负责取消（关闭生成器即关闭上游连接）。"""

    @property
    def label(self) -> str:
        return f"{self.cfg.provider_label} / {self.cfg.model}"
