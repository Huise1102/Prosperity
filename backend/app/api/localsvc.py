"""本地模型服务接口：设置页「服务器模型」里每个接入点的启动 / 停止 / 状态。

只管理由本应用拉起的进程；用户手动起的服务状态显示为「已就绪」，但停止按钮会提示
到原终端关闭，不会误杀别的进程。
"""

from __future__ import annotations

from fastapi import APIRouter

from ..core import localsvc

router = APIRouter()


@router.get("/localsvc/{provider_id}")
async def service_status(provider_id: str) -> dict:
    return localsvc.status(provider_id)


@router.post("/localsvc/{provider_id}/start")
async def start_service(provider_id: str) -> dict:
    return localsvc.start(provider_id)


@router.post("/localsvc/{provider_id}/stop")
async def stop_service(provider_id: str) -> dict:
    return localsvc.stop(provider_id)
