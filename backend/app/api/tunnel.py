"""SSH 隧道控制接口：图形化启动/停止隧道，连接 AutoDL vLLM。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..core.tunnel import get_tunnel

router = APIRouter()


@router.get("/tunnel")
async def tunnel_status() -> dict[str, Any]:
    return get_tunnel().status()


@router.post("/tunnel/start")
async def tunnel_start() -> dict[str, Any]:
    return get_tunnel().start()


@router.post("/tunnel/stop")
async def tunnel_stop() -> dict[str, Any]:
    return get_tunnel().stop()
