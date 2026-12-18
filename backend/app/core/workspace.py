"""工作区：文件管理与工具共用的一套路径规则。

设计取舍：
- **一个根**：默认是仓库根，`HARNESS_WORKSPACE` 可指到别处（真正干活时通常是另一个代码库）。
- **对外一律用相对路径**：POSIX 分隔符，前端只认 `backend/app/main.py` 这种形式，换平台不会串。
- **越界与黑名单在这里一次性拦掉**：黑名单目录（`.git` / `.venv` / `node_modules` …）既不进树，
  也不许读；`.env` / `harness.db` 这类文件连读都不给。工具和 HTTP 接口走同一套判断，不会两处不一致。
"""

from __future__ import annotations

import os
from pathlib import Path

from .config import REPO_ROOT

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
