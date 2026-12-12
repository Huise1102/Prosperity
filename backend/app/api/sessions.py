"""会话 CRUD：刷新页面还能回看历史。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..core.config import load_settings
from ..store.db import get_store

router = APIRouter()


class NewSession(BaseModel):
    title: str = "新会话"
    model_id: str | None = None


@router.get("/sessions")
async def list_sessions() -> dict:
    return {"sessions": get_store().list_sessions()}


@router.post("/sessions")
async def create_session(body: NewSession) -> dict:
    settings = load_settings()
    return get_store().create_session(body.title, body.model_id or settings.default_model_id)


@router.get("/sessions/{session_id}/messages")
async def session_messages(session_id: str) -> dict:
    store = get_store()
    if store.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"session_id": session_id, "messages": store.messages(session_id)}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    get_store().delete_session(session_id)
    return {"ok": True}


@router.get("/stats")
async def stats() -> dict:
    return get_store().stats()
