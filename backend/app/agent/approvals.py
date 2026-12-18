"""写盘前的确认闸：模型想改文件时先问一句。

为什么用进程内的 `asyncio.Event`：
- 一条 SSE 连接就是一次 run，泵在等审批时本来就阻塞着，天然串行；
- 进程内字典对单进程部署足够了（多 worker 会各等各的，这恰好也是想要的行为：不会跨进程串味）；
- 不用轮询、不用数据库轮询表，超时就是 `wait_for`。

超时（默认 5 分钟）按**拒绝**处理：宁可让模型换个说法，也别在你离开电脑时替你把文件改了。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

TIMEOUT = 300.0

_pending: dict[str, "Pending"] = {}


@dataclass
class Pending:
    id: str
    run_id: str
    call_id: str
    tool: str
    path: str
    summary: str
    diff: str
    created_at: float = field(default_factory=time.time)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    allow: bool = False
    reason: str = ""


def create(
    *, run_id: str, call_id: str, tool: str, path: str, summary: str, diff: str
) -> Pending:
    pending = Pending(
        id=f"a_{uuid.uuid4().hex[:10]}",
        run_id=run_id,
        call_id=call_id,
        tool=tool,
        path=path,
        summary=summary,
        diff=diff,
    )
    _pending[pending.id] = pending
    return pending


def resolve(approval_id: str, allow: bool, reason: str = "") -> Pending | None:
    pending = _pending.pop(approval_id, None)
    if pending is None:
        return None
    pending.allow = allow
    pending.reason = reason or ("已批准" if allow else "已拒绝")
    pending.event.set()
    return pending


def cancel_run(run_id: str) -> int:
    """run 结束（断开/取消）时把所有挂起的审批按拒绝收掉，别让协程悬着。"""
    hits = [p for p in _pending.values() if p.run_id == run_id]
    for pending in hits:
        resolve(pending.id, False, "这一轮已经结束")
    return len(hits)


def waiting() -> list[dict]:
    """排障用：现在有哪些审批在等。"""
    return [
        {"id": p.id, "run_id": p.run_id, "path": p.path, "tool": p.tool, "age_s": round(time.time() - p.created_at, 1)}
        for p in _pending.values()
    ]


async def wait(pending: Pending, timeout: float | None = None) -> tuple[bool, str]:
    # 默认值在调用时取模块变量，测试里改 TIMEOUT 才有效
    timeout = TIMEOUT if timeout is None else timeout
    try:
        await asyncio.wait_for(pending.event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        _pending.pop(pending.id, None)
        return False, f"等了 {int(timeout)} 秒没人确认，按拒绝处理"
    return pending.allow, pending.reason
