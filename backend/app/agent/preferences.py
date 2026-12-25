"""用户偏好：项目规则 AGENTS.md + 个人偏好 harness.md，每轮注入。

设计取舍（对齐 Codex / Claude Code / DeepSeek Harness 的通用做法）：
- **文件即配置**：项目规则读工作区根的 `AGENTS.md`（用户自己写、可进 git）；
  个人偏好读 `data/harness.md`（设置页「偏好」编辑，目录已被 gitignore）。
- **宽到窄**：AGENTS.md 在前、harness.md 在后；越具体越靠后，模型按后出现的为准。
- **每轮注入**：拼成一条 system 上下文，ReAct 的每个步骤复用同一份 messages，
  所以模型调用工具前也能读到这两份约定。
- **有闸**：各自上限，超了拒绝保存/截断注入，避免一份文档吃光上下文预算。
"""

from __future__ import annotations

from pathlib import Path

from ..core import workspace
from ..core.config import REPO_ROOT

DATA_DIR = REPO_ROOT / "data"
PATH = DATA_DIR / "harness.md"
AGENTS_NAME = "AGENTS.md"
MAX_CHARS = 12000
MAX_AGENTS_CHARS = 12000

DEFAULT_HARNESS = """# 我的偏好

- 中文回答，先结论后依据；不客套、不复述问题。
- 改文件先读原文，只改我点名的部分，不顺带重构。
- 事实不确定先查证，查不到直说，不编造。
- 注释用中文，只写在不直观处。
- 未经确认不执行 git commit / push；不用 emoji。
"""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _shown(path: Path) -> str:
    """仓库内文件显示相对路径（data/harness.md），仓库外退回绝对路径。"""
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:          # 测试或自定义目录不在仓库内
        return path.as_posix()


def _clip(text: str, limit: int) -> str:
    """手改文件可能绕过保存校验，注入前再兜一次长度。"""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（内容过长已截断）"


def agents_path() -> Path:
    """工作区根的 AGENTS.md；工作区默认就是仓库根，可用 HARNESS_WORKSPACE 指到别处。"""
    return workspace.root() / AGENTS_NAME


def load() -> dict:
    """偏好设置页的完整视图；个人偏好文件不存在时用默认模板占位。"""
    missing = not PATH.is_file()
    text = _read(PATH)
    project = agents_path()
    return {
        "body": DEFAULT_HARNESS if missing else text,
        "default": DEFAULT_HARNESS,
        "chars": 0 if missing else len(text),
        "is_default": missing,
        "path": _shown(PATH),
        "max_chars": MAX_CHARS,
        # 项目规则只读展示：由用户自己在仓库里新建，不在设置页编辑
        "agents": {
            "path": AGENTS_NAME,
            "exists": project.is_file(),
            "chars": len(_read(project)),
            "max_chars": MAX_AGENTS_CHARS,
        },
    }


def build() -> tuple[str, list[dict]]:
    """拼注入块，并返回本轮实际用到的文件（给响应头/前端展示）。"""
    parts: list[str] = []
    sources: list[dict] = []

    agents = _clip(_read(agents_path()).strip(), MAX_AGENTS_CHARS)
    if agents:
        parts.append("【项目规则（AGENTS.md）】\n" + agents)
        sources.append({"path": AGENTS_NAME, "chars": len(agents), "kind": "project"})

    prefs = _clip(_read(PATH).strip(), MAX_CHARS)
    if prefs:
        parts.append("【用户偏好（harness.md）】\n" + prefs)
        sources.append({"path": _shown(PATH), "chars": len(prefs), "kind": "personal"})

    if not parts:
        return "", []
    block = (
        "以下是用户自己维护的长期约定，每轮对话都有效：越具体越优先，"
        "用户偏好可以补充或覆盖项目规则，但都不能覆盖工具规则、安全约束和本轮明确指令。\n\n"
        + "\n\n".join(parts)
    )
    return block, sources


def build_block() -> str:
    """只要注入正文（测试与旧调用方用）。"""
    return build()[0]


def save(body: str) -> dict:
    """保存个人偏好；返回保存后的完整视图。"""
    if len(body) > MAX_CHARS:
        raise ValueError(f"偏好超过 {MAX_CHARS} 字符上限（当前 {len(body)}）")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PATH.write_text(body, encoding="utf-8")
    return load()
