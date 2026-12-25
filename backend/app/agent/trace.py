"""执行轨迹：给每条回答留一份可回看的处理记录。

形状对齐问答类项目的 Trace（trace_id / created_at / nodes / elapsed_ms），
节点换成这个 harness 自己的阶段：上下文装配、模型调用、工具执行、守卫纠正。
node 只放机器名，中文标签由前端映射，后端不掺展示文案。
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

# 单个节点里参数/结果的截断长度：trace 要能看懂，但不能把整份文件塞进库里
ARGS_CLIP = 300
RESULT_CLIP = 400


def clip(text: object, limit: int) -> str:
    value = "" if text is None else str(text)
    return value if len(value) <= limit else value[:limit] + f"…(+{len(value) - limit})"


class Trace:
    """一轮请求的轨迹收集器。loop 往里追加节点，chat 负责快照与落库。"""

    def __init__(self, *, run_id: str = "", session_id: str = "",
                 message: str = "", model: str = "") -> None:
        self.trace_id = f"trace_{uuid.uuid4().hex[:12]}"
        self.run_id = run_id
        self.session_id = session_id
        self.message = message[:2000]
        self.model = model
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.nodes: list[dict[str, Any]] = []

    def add(self, node: str, *, elapsed_ms: float = 0.0, **fields: Any) -> None:
        self.nodes.append({"node": node, "elapsed_ms": round(elapsed_ms, 1), **fields})

    def snapshot(self, *, finish: str = "stop", elapsed_ms: int = 0,
                 usage: Any = None) -> dict[str, Any]:
        """整轮结束时的完整轨迹；还没跑完就取快照也不会报错。"""
        return {
            "trace_id": self.trace_id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "message": self.message,
            "model": self.model,
            "finish": finish,
            "steps": sum(1 for n in self.nodes if n["node"] == "model_call"),
            "tool_calls": sum(1 for n in self.nodes if n["node"] == "tool_call"),
            "elapsed_ms": elapsed_ms,
            "usage": {
                "prompt_tokens": getattr(usage, "prompt_tokens", 0),
                "completion_tokens": getattr(usage, "completion_tokens", 0),
                "ttft_ms": getattr(usage, "ttft_ms", 0),
            },
            "nodes": self.nodes,
        }


def stopwatch() -> float:
    return time.perf_counter()


def since(started: float) -> float:
    return (time.perf_counter() - started) * 1000
