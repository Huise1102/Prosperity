"""审批端点：给挂起的写入一个结论。

故意做成独立的一次 HTTP：SSE 那条连接还在推送，不能被这次确认堵住。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..agent import approvals as gate

router = APIRouter()


class Decision(BaseModel):
    allow: bool
    reason: str = ""


@router.post("/approvals/{approval_id}")
async def decide(approval_id: str, body: Decision) -> dict:
    # 注意是 async：asyncio.Event.set() 必须在事件循环线程里调，不能丢给线程池
    pending = gate.resolve(approval_id, body.allow, body.reason)
    if pending is None:
        raise HTTPException(status_code=404, detail="这个审批不存在或已有结论")
    return {"ok": True, "allow": body.allow, "path": pending.path}


@router.get("/approvals")
def list_pending() -> dict:
    return {"pending": gate.waiting()}
