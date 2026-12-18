"""已注册工具清单（只读）：设置页「插件」分组直接读注册表，避免文档与代码各说各话。"""

from __future__ import annotations

from fastapi import APIRouter

from ..agent import tools

router = APIRouter()


@router.get("/tools")
async def list_tools() -> dict:
    return {"tools": tools.catalog()}
