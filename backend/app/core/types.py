"""内部消息与请求参数模型 —— 与各家协议解耦。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass(slots=True)
class ChatMessage:
    role: str                      # system | user | assistant | tool
    content: str = ""
    name: str | None = None        # tool 名 / 可选
    tool_call_id: str | None = None
    # 只有当 assistant 发起工具调用时才有值，格式为 OpenAI 的
    # [{"id":..., "type":"function", "function":{"name":..., "arguments":"<json 字符串>"}}]
    # 下一轮必须原样回传，否则上游会认为 tool 消息是凭空出现的
    tool_calls: list[dict[str, Any]] | None = None

    def to_openai(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.role == "tool" and self.tool_call_id:
            msg["tool_call_id"] = self.tool_call_id
        if self.name and self.role in ("tool", "function"):
            msg["name"] = self.name
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        return msg

    def to_ollama(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.role == "tool":
            msg["tool_name"] = self.name or "tool"
        if self.tool_calls:
            # Ollama 的 arguments 是对象而非字符串，能解析就还原成对象
            msg["tool_calls"] = [
                {
                    "function": {
                        "name": tc.get("function", {}).get("name", ""),
                        "arguments": _as_args_object(tc.get("function", {}).get("arguments")),
                    }
                }
                for tc in self.tool_calls
            ]
        return msg


def _as_args_object(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return {"_raw": raw}
        return parsed
    return {}


@dataclass(slots=True)
class ChatOptions:
    temperature: float = 0.7
    max_tokens: int = 4096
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
