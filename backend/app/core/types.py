"""内部消息与请求参数模型 —— 与各家协议解耦。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass(slots=True)
class ChatMessage:
    role: str                      # system | user | assistant | tool
    content: str = ""
    name: str | None = None        # tool 名 / 可选
    tool_call_id: str | None = None

    def to_openai(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.role == "tool" and self.tool_call_id:
            msg["tool_call_id"] = self.tool_call_id
        if self.name and self.role in ("tool", "function"):
            msg["name"] = self.name
        return msg

    def to_ollama(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.role == "tool":
            msg["tool_name"] = self.name or "tool"
        return msg


@dataclass(slots=True)
class ChatOptions:
    temperature: float = 0.7
    max_tokens: int = 1024
    thinking: bool = False
    context_window: int = 8192
    extra_body: dict[str, Any] = field(default_factory=dict)
    tools: list[dict[str, Any]] | None = None
    keep_alive: str = "30m"


def to_messages(items: Iterable[dict[str, Any]]) -> list[ChatMessage]:
    out: list[ChatMessage] = []
    for it in items:
        role = it.get("role") or "user"
        out.append(
            ChatMessage(
                role=role,
                content=it.get("content") or "",
                name=it.get("name"),
                tool_call_id=it.get("tool_call_id"),
            )
        )
    return out
