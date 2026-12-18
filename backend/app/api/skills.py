"""技能接口：设置页「技能」分组用。

- GET    列出现有技能（内置 + 用户）
- POST   新建或覆盖一条用户技能（写入 data/skills/，不改仓库内置文件）
- DELETE 删除用户技能；内置技能没有用户文件，删不掉
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..agent import skills

router = APIRouter()


def _public(item: dict) -> dict:
    return {
        "id": item["id"],
        "name": item["name"],
        "description": item["description"],
        "body": item["body"],
        "chars": len(item["body"]),
        "source": item["source"],
    }


class SkillInput(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=200)
    body: str = Field(min_length=1, max_length=20000)


@router.get("/skills")
async def list_skills() -> dict:
    return {
        "skills": [_public(s) for s in skills.list_skills()],
        "dirs": ["skills/", "data/skills/"],
        "max_chars": skills.MAX_CHARS,
    }


@router.post("/skills")
async def save_skill(req: SkillInput) -> dict:
    try:
        item = skills.save(req.id, req.name, req.description, req.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "skill": _public(item)}


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str) -> dict:
    if not skills.delete(skill_id):
        raise HTTPException(status_code=404, detail="没有可删除的用户技能（内置技能不能删除）")
    return {"ok": True}
