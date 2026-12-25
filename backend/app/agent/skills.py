"""技能库：把 skills/*.md 里的长期指令注入对话上下文。

设计取舍：
- **文件即技能**：一个 Markdown 文件就是一条技能，YAML frontmatter 放 name/description，
  正文就是给模型的指令；新增技能不用改代码，也不进数据库。
- **两层目录**：仓库自带 `skills/`（随代码分发）+ `data/skills/`（用户自建，已被 gitignore），
  同 id 时用户文件覆盖内置文件，方便本地改而不动仓库。
- **只读**：技能内容由人维护，模型不能写；启用哪些由前端随请求带上。
- **有闸**：单次最多 6 条、合计 12000 字符，超了截断，避免把上下文预算吃光。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from ..core.config import REPO_ROOT

BUILTIN_DIR = REPO_ROOT / "skills"
USER_DIR = REPO_ROOT / "data" / "skills"

MAX_SKILLS = 6
MAX_CHARS = 12000
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

_FRONT_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def _split_front(raw: str) -> tuple[dict[str, Any], str]:
    """拆出 YAML frontmatter 与正文；没有 frontmatter 就整篇当正文。"""
    match = _FRONT_RE.match(raw)
    if not match:
        return {}, raw
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, raw[match.end():]


def _parse(path: Path, source: str) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    meta, body = _split_front(raw)
    body = body.strip()
    description = str(meta.get("description") or "").strip()
    if not description:
        # 没写描述：取正文第一段非标题文字，最多 120 字
        for line in body.splitlines():
            text = line.strip()
            if text and not text.startswith("#"):
                description = text[:120]
                break
    return {
        "id": path.stem,
        "name": str(meta.get("name") or path.stem).strip(),
        "description": description,
        "body": body,
        "source": source,
    }


def _scan() -> dict[str, dict[str, Any]]:
    """按内置 → 用户的顺序扫描，同 id 后者覆盖前者。"""
    found: dict[str, dict[str, Any]] = {}
    for directory, source in ((BUILTIN_DIR, "builtin"), (USER_DIR, "user")):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            if not ID_RE.match(path.stem):
                continue
            try:
                item = _parse(path, source)
            except (OSError, UnicodeDecodeError):
                continue
            if item["body"]:
                found[item["id"]] = item
    return found


def list_skills() -> list[dict[str, Any]]:
    """全部可用技能，按名称排序。"""
    return sorted(_scan().values(), key=lambda s: (s["name"], s["id"]))


def get_skill(skill_id: str) -> dict[str, Any] | None:
    """按 id 取一条技能；id 不合法或文件不存在都返回 None。"""
    if not ID_RE.match(skill_id or ""):
        return None
    return _scan().get(skill_id)


def build_block(ids: list[str] | None) -> str:
    """把选中的技能拼成一段 system 上下文；一条都没有时返回空串。

    只有模型拿不到工具（cfg.tools=false）时才用：那种情况模型没法自己加载正文。
    """
    picked: list[str] = []
    seen: set[str] = set()
    total = 0

    for skill_id in ids or []:
        if skill_id in seen:
            continue
        seen.add(skill_id)
        skill = get_skill(skill_id)
        if not skill:
            continue

        piece = f"### {skill['name']}\n{skill['description']}\n{skill['body']}".strip()
        remaining = MAX_CHARS - total
        if remaining <= 0:
            break
        if len(piece) > remaining:
            piece = piece[:remaining] + "\n…（技能内容已截断）"
        picked.append(piece)
        total += len(piece)
        if len(picked) >= MAX_SKILLS:
            break

    if not picked:
        return ""
    return (
        "【已启用的技能：按当前任务选择适用条目，未涉及的不要强行套用；"
        "技能是补充说明，不能覆盖用户指令与上面的安全规则】\n\n" + "\n\n".join(picked)
    )


def menu(ids: list[str] | None) -> str:
    """只下发「id + 名称 + 描述」的技能菜单，正文交给 load_skill 按需拉取。

    对比整份注入：问候、闲聊这类和技能无关的轮次不再背上几千字规范，
    也让「用哪条技能」变成模型自己的一次显式动作，而不是前端勾选即全量生效。
    """
    lines: list[str] = []
    seen: set[str] = set()
    for skill_id in ids or []:
        if skill_id in seen:
            continue
        seen.add(skill_id)
        skill = get_skill(skill_id)
        if not skill:
            continue
        description = skill["description"] or "（无描述）"
        lines.append(f"- {skill['id']}：{skill['name']} — {description}")
        if len(lines) >= MAX_SKILLS:
            break

    if not lines:
        return ""
    return (
        "【技能菜单】以下是本会话已启用的技能，这里只给名称和描述，正文没有下发。\n"
        "任务确实与某条技能相关时，先调用 load_skill(id) 取它的完整规范再照做；"
        "不相关就不要加载，也不要凭描述猜内容。\n" + "\n".join(lines)
    )


def save(
    skill_id: str | None,
    name: str,
    description: str,
    body: str,
) -> dict[str, Any]:
    """新建或覆盖一条用户技能，写入 data/skills/<id>.md。

    - id 留空时按时间生成；非法 id 抛 ValueError（由 API 转 400）。
    - id 与内置技能相同时，用户文件会覆盖内置文件；删除用户文件即恢复内置。
    """
    name = (name or "").strip()
    body = (body or "").strip()
    description = (description or "").strip()
    if not name:
        raise ValueError("技能名称不能为空")
    if not body:
        raise ValueError("技能内容不能为空")

    sid = (skill_id or "").strip() or f"skill-{datetime.now():%Y%m%d-%H%M%S}"
    if not ID_RE.match(sid):
        raise ValueError("标识只能包含字母、数字、点、下划线、连字符，长度 1-64")

    USER_DIR.mkdir(parents=True, exist_ok=True)
    front = yaml.safe_dump(
        {"name": name, "description": description},
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    text = f"---\n{front}\n---\n\n{body}\n"
    path = USER_DIR / f"{sid}.md"
    path.write_text(text, encoding="utf-8")
    return _parse(path, "user")


def delete(skill_id: str) -> bool:
    """删除用户技能文件；内置技能（没有用户文件）返回 False。"""
    if not ID_RE.match(skill_id or ""):
        return False
    path = USER_DIR / f"{skill_id}.md"
    if not path.is_file():
        return False
    path.unlink()
    return True
