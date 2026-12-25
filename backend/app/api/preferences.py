"""偏好接口：设置页「偏好」分组用。

- GET /preferences 读 data/harness.md（文件不存在时回默认模板）
- PUT /preferences 保存偏好正文
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..agent import preferences

router = APIRouter()


class HarnessInput(BaseModel):
    body: str = Field(default="", max_length=20000)


@router.get("/preferences")
async def get_preferences() -> dict:
    return preferences.load()


@router.put("/preferences")
async def put_preferences(payload: HarnessInput) -> dict:
    try:
        return preferences.save(payload.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
