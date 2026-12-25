"""诊断回灌：改动落盘后自动执行仓库声明的检查命令，失败摘要交回模型。

设计取舍：
- **只跑仓库声明的命令**：来源是工作区 `.harness/checks.json` 或环境变量
  `HARNESS_CHECK_CMDS`，绝不由模型临时决定跑什么。没声明就整段跳过，默认零开销。
- **cwd 锁在工作区内**：命令条目的 `cwd` 走 `workspace.resolve_in_root`，越界或不存在直接跳过。
- **失败即停**：第一条不过就不跑后面的（多半是同一条链上的连带错误），
  摘要只留错误行，避免把几千字测试输出灌进上下文。
- **命令不存在不算失败**：`python`/`pnpm` 没装时会报 exit 127/9009，
  这时不能让模型去「修」一个不存在的工具，按跳过处理。
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import workspace
from .tools import _decode, _kill_tree

CONFIG_REL = ".harness/checks.json"
ENV_KEY = "HARNESS_CHECK_CMDS"
TIMEOUT = 60.0        # 单条命令上限：全量 pytest / tsc 也就这个量级
DIGEST_MAX = 1200     # 回灌摘要上限，够放几十行报错
TAIL_LINES = 12       # 没有明显错误行时，退化成「最后几行」

# 能指导修复的行：pytest 的 FAILED/Error、tsc 的 error TS、Python 的 Traceback
_FATAL = re.compile(r"(FAILED|ERROR|error TS|Traceback|AssertionError|SyntaxError|错误|失败)", re.I)
# 命令本身不存在（不同 shell 的说法不一样）
_MISSING = re.compile(
    r"(not recognized as an internal|不是内部或外部命令|command not found|No such file or directory)",
    re.I,
)


@dataclass(slots=True)
class Check:
    """一条待执行的检查命令。cwd 用相对工作区根的 POSIX 路径。"""

    cmd: str
    cwd: str = "."
    name: str = ""
    when: tuple[str, ...] = ()
    source: str = ""


def declared() -> tuple[list[dict[str, Any]], str]:
    """读取声明的检查命令：`.harness/checks.json` 优先，其次环境变量。返回 (条目, 来源)。"""
    path = workspace.root() / CONFIG_REL
    if path.is_file():
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            raw = raw.get("checks")
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)], CONFIG_REL
    env = (os.environ.get(ENV_KEY) or "").strip()
    if env:
        specs = [{"cmd": part.strip()} for part in env.split(";") if part.strip()]
        return specs, f"env:{ENV_KEY}"
    return [], ""


def discover(changed: list[str] | None = None) -> list[Check]:
    """筛出本轮该跑的命令：`when` 与改动文件匹配、cwd 在工作区内且存在。"""
    specs, source = declared()
    paths = [p for p in (changed or []) if p]
    out: list[Check] = []
    for spec in specs:
        cmd = str(spec.get("cmd") or "").strip()
        if not cmd:
            continue
        when = tuple(str(w).strip() for w in (spec.get("when") or []) if str(w).strip())
        if when and not any(_matches(p, when) for p in paths):
            continue
        try:
            cwd = workspace.resolve_in_root(str(spec.get("cwd") or ""))
        except ValueError:
            continue
        if not cwd.is_dir():
            continue
        out.append(
            Check(
                cmd=cmd,
                cwd=workspace.display(cwd),
                name=str(spec.get("name") or cmd)[:80],
                when=when,
                source=source,
            )
        )
    return out


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    """路径是否命中任意 when 通配。

    fnmatch 里 `**/` 视作「至少一层目录」，所以 `backend/**/*.py` 匹配不到
    `backend/a.py`；这里同时试一次去掉 `**/` 的写法，让两层含义都成立。
    """
    for pat in patterns:
        if fnmatch.fnmatch(path, pat):
            return True
        if "**/" in pat and fnmatch.fnmatch(path, pat.replace("**/", "")):
            return True
    return False


async def run(
    items: list[Check], *, timeout: float = TIMEOUT
) -> tuple[bool, str, list[dict[str, Any]]]:
    """依次执行，第一条失败就停。返回 (是否全过, 回灌摘要, 每条的记录)。"""
    runs: list[dict[str, Any]] = []
    for item in items:
        at = time.perf_counter()
        code, text, timed_out = await _exec(item, timeout)
        record: dict[str, Any] = {
            "name": item.name,
            "cmd": item.cmd,
            "cwd": item.cwd,
            "ok": code == 0 and not timed_out,
            "exit": code,
            "timed_out": timed_out,
            "elapsed_ms": round((time.perf_counter() - at) * 1000, 1),
        }
        if not record["ok"] and _missing_tool(code, text):
            record.update(ok=True, skipped="命令不可用")
            runs.append(record)
            continue
        record["digest"] = "" if record["ok"] else _digest(text)
        runs.append(record)
        if not record["ok"]:
            if timed_out:
                head = f"运行 `{item.cmd}`（cwd={item.cwd}）超过 {timeout:.0f}s 仍未结束，已终止"
            else:
                head = f"运行 `{item.cmd}`（cwd={item.cwd}）未通过：exit={code}"
            return False, f"{head}\n{_digest(text, timed_out=timed_out)}", runs
    names = "、".join(r["name"] for r in runs) or "（无）"
    return True, f"自动检查通过：{names}", runs


async def _exec(item: Check, timeout: float) -> tuple[int, str, bool]:
    """跑一条命令，返回 (exit, 输出, 是否超时)。cwd 再校验一次，不信调用方。"""
    cwd = workspace.resolve_in_root(item.cwd)
    env = dict(os.environ)
    # 让 `python` 命中后端自己的解释器：venv 里的 pytest 才在
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"   # 检查不该在工作区里留下 __pycache__
    proc = await asyncio.create_subprocess_shell(
        item.cmd,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        _kill_tree(proc.pid)
        return -1, "", True
    return proc.returncode or 0, _decode(out or b""), False


def _digest(text: str, *, timed_out: bool = False, limit: int = DIGEST_MAX) -> str:
    """只留能指导修复的行：优先错误行，其次末尾几行；超长时保留尾部。"""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "（超时，没有输出）" if timed_out else "（没有输出）"
    hits = [ln for ln in lines if _FATAL.search(ln)]
    body = "\n".join(hits[:30]) if hits else "\n".join(lines[-TAIL_LINES:])
    if len(body) > limit:
        body = "…（前文已省略）\n" + body[-limit:]
    return body


def _missing_tool(code: int, text: str) -> bool:
    """命令根本不存在：127/9009 直接判定；其余按提示语判断，但不吞掉真实的报错。"""
    if code in (127, 9009):
        return True
    return code != 0 and bool(_MISSING.search(text)) and not _FATAL.search(text)
