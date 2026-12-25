"""统一事件模型：所有后端都归一化成这串事件，业务层只认事件不认 provider。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, ClassVar

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@dataclass(slots=True)
class Event:
    TYPE: ClassVar[str] = "event"

    def payload(self) -> dict[str, Any]:
        return {"type": self.TYPE, **asdict(self)}


@dataclass(slots=True)
class Start(Event):
    TYPE: ClassVar[str] = "start"
    run_id: str
    model_id: str
    model: str


@dataclass(slots=True)
class TextDelta(Event):
    TYPE: ClassVar[str] = "text"
    text: str


@dataclass(slots=True)
class TextReset(Event):
    """本轮已流出的文本作废：守卫触发会重新回答，前端与落库都要清掉旧文本。"""
    TYPE: ClassVar[str] = "text_reset"
    reason: str = ""


@dataclass(slots=True)
class ReasoningDelta(Event):
    TYPE: ClassVar[str] = "reasoning"
    text: str


@dataclass(slots=True)
class ToolCall(Event):
    TYPE: ClassVar[str] = "tool_call"
    id: str
    name: str
    args: str          # 原始 JSON 字符串（分片已按 index 合并）


@dataclass(slots=True)
class ToolResult(Event):
    TYPE: ClassVar[str] = "tool_result"
    id: str
    ok: bool
    content: str


@dataclass(slots=True)
class Approval(Event):
    """写盘前的确认请求：前端弹条，POST /api/approvals/{id} 给结论。"""
    TYPE: ClassVar[str] = "approval"
    id: str
    call_id: str
    tool: str
    path: str
    summary: str
    added: int = 0
    removed: int = 0
    created: bool = False
    diff: str = ""


@dataclass(slots=True)
class Change(Event):
    """一次写盘的结果摘要：前端据此在工具卡片上挂「+N −M」，并可跳到 diff。"""
    TYPE: ClassVar[str] = "change"
    id: str
    call_id: str
    path: str
    tool: str
    added: int = 0
    removed: int = 0
    created: bool = False


@dataclass(slots=True)
class PlanEvent(Event):
    """任务清单更新：模型调 todo_write 后推送整份清单，前端覆盖式渲染。"""
    TYPE: ClassVar[str] = "plan"
    items: list[dict[str, str]]


@dataclass(slots=True)
class Usage(Event):
    TYPE: ClassVar[str] = "usage"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ttft_ms: int = 0


@dataclass(slots=True)
class TraceEvent(Event):
    """整轮执行轨迹：前端挂在回答下方，展开可看每个处理节点。"""
    TYPE: ClassVar[str] = "trace"
    trace: dict[str, Any]


@dataclass(slots=True)
class End(Event):
    TYPE: ClassVar[str] = "end"
    reason: str = "stop"           # stop | length | aborted | error
    elapsed_ms: int = 0


@dataclass(slots=True)
class ErrorEvent(Event):
    TYPE: ClassVar[str] = "error"
    code: str
    message: str
    detail: str = ""
    hint: str = ""


def encode(ev: Event) -> str:
    """编码为一条 SSE 消息。"""
    return f"event: {ev.TYPE}\ndata: {json.dumps(ev.payload(), ensure_ascii=False)}\n\n"


PING = ": ping\n\n"
