"""工作区：文件管理与工具共用的一套路径规则。

设计取舍：
- **一个根**：默认是仓库根，`HARNESS_WORKSPACE` 可指到别处（真正干活时通常是另一个代码库）。
- **对外一律用相对路径**：POSIX 分隔符，前端只认 `backend/app/main.py` 这种形式，换平台不会串。
- **越界与黑名单在这里一次性拦掉**：黑名单目录（`.git` / `.venv` / `node_modules` …）既不进树，
  也不许读；`.env` / `harness.db` 这类文件连读都不给。工具和 HTTP 接口走同一套判断，不会两处不一致。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .config import REPO_ROOT

# 切换过的工作区要跨重启记住，否则每次启动都退回仓库根
STATE_FILE = REPO_ROOT / "data" / "workspace.json"
RECENT_MAX = 6


def _state_file() -> Path:
    """状态文件路径；测试用 `HARNESS_WORKSPACE_STATE` 指到临时目录，别动用户真实状态。"""
    raw = (os.environ.get("HARNESS_WORKSPACE_STATE") or "").strip()
    return Path(raw) if raw else STATE_FILE

# 不扫、不读的目录：体积大且对模型没用，扫一遍能把界面卡死
DENY_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".screenshots",
    "dist",
    "build",
    "release",
}

# 敏感文件：不进树、不可读
DENY_NAMES = {".env", ".env.local", "harness.db"}

MAX_READ_BYTES = 200_000


def _load_state() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        _state_file().parent.mkdir(parents=True, exist_ok=True)
        _state_file().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def root() -> Path:
    """工作区根目录（每次读环境变量，方便不重启就改）。"""
    raw = (os.environ.get("HARNESS_WORKSPACE") or "").strip()
    if not raw:
        return REPO_ROOT
    try:
        candidate = Path(raw).expanduser().resolve()
    except OSError:
        return REPO_ROOT
    return candidate if candidate.is_dir() else REPO_ROOT


def recent() -> list[str]:
    """最近切换过的工作区（新的在前），给前端「切换」弹窗做快捷入口。

    只回还存在的目录：临时目录被删掉后不该继续出现在列表里点进去报错。
    """
    items = _load_state().get("recent") or []
    return [str(p) for p in items if isinstance(p, str) and Path(p).is_dir()]


def load_state() -> None:
    """启动时把上次选的工作区恢复到环境变量里（显式设过 HARNESS_WORKSPACE 的以它为准）。"""
    if (os.environ.get("HARNESS_WORKSPACE") or "").strip():
        return
    saved = str(_load_state().get("root") or "").strip()
    if saved and Path(saved).is_dir():
        os.environ["HARNESS_WORKSPACE"] = saved


def set_root(raw: str) -> Path:
    """切换工作区：校验目录存在后写进环境变量并落盘，工具与文件接口下一跳就生效。"""
    candidate = Path((raw or "").strip()).expanduser()
    if not candidate.is_dir():
        raise ValueError(f"目录不存在：{raw}")
    candidate = candidate.resolve()
    os.environ["HARNESS_WORKSPACE"] = str(candidate)
    state = _load_state()
    items = [str(candidate)] + [p for p in state.get("recent") or [] if str(p) != str(candidate)]
    _save_state({"root": str(candidate), "recent": items[:RECENT_MAX]})
    return candidate


def resolve_in_root(raw: str) -> Path:
    """把用户给的相对路径锁在工作区内，越界 / 黑名单直接抛 ValueError。"""
    base = root()
    rel = (raw or ".").strip().lstrip("/\\")
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"路径越界：{raw!r} 不在工作区内")
    parts = target.relative_to(base).parts
    if any(p in DENY_DIRS for p in parts):
        raise ValueError(f"该目录被禁止访问：{'/'.join(parts) or '.'}")
    if target.name in DENY_NAMES:
        raise ValueError(f"该文件被禁止访问：{target.name}")
    return target


def display(path: Path) -> str:
    """绝对路径 → 相对根的 POSIX 形式（根本身返回 "."）。"""
    try:
        return path.relative_to(root()).as_posix() or "."
    except ValueError:
        return path.as_posix()


def is_blocked(name: str) -> bool:
    return name in DENY_DIRS or name in DENY_NAMES


def is_hidden(name: str) -> bool:
    """点开头的条目：默认在树里隐藏，但允许显式查看（前端有开关）。"""
    return name.startswith(".") and name not in (".", "..")
