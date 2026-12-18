"""Ollama 本地服务控制接口：图形化启动/停止本机 Ollama。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..core.ollama import get_ollama

router = APIRouter()


@router.get("/ollama")
async def ollama_status() -> dict[str, Any]:
    return get_ollama().status()


@router.post("/ollama/start")
async def ollama_start() -> dict[str, Any]:
    return get_ollama().start()


@router.post("/ollama/stop")
async def ollama_stop() -> dict[str, Any]:
    return get_ollama().stop()
