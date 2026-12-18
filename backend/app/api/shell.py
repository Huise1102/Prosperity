"""终端接口：右侧「终端」视图用，在工作区里执行单条 shell 命令。

和 agent 的 run_shell 工具是两回事：这里是用户直接在界面里敲命令，
不需要审批闸（用户本人就是操作者），但要锁在工作区内、限时、截断输出。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel

from ..core import workspace

router = APIRouter()

SHELL_TIMEOUT = 30.0
MAX_OUTPUT = 200_000  # 输出截断上限（比 agent 工具宽松，毕竟是给人看的）


class ShellRequest(BaseModel):
    command: str
    cwd: str = ""


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        os.kill(pid, 9)
    except OSError:
        pass


@router.post("/shell")
async def run_shell(req: ShellRequest) -> dict:
    command = req.command.strip()
    if not command:
        return {"ok": False, "output": "", "code": -1, "error": "命令不能为空"}

    raw_cwd = req.cwd.strip()
    try:
        cwd = workspace.resolve_in_root(raw_cwd) if raw_cwd else workspace.root()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": "", "code": -1, "error": f"工作目录不合法：{exc}"}

    if not cwd.is_dir():
        return {"ok": False, "output": "", "code": -1, "error": f"运行目录不存在：{workspace.display(cwd)}"}

    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=SHELL_TIMEOUT)
    except asyncio.TimeoutError:
        _kill_tree(proc.pid)
        return {
            "ok": False,
            "output": "",
            "code": -1,
            "cwd": workspace.display(cwd),
            "error": f"命令超过 {SHELL_TIMEOUT:.0f}s 未结束，已连同子进程终止",
        }

    text = _decode(out or b"").strip()
    code = proc.returncode or 0
    body = text or "（无输出）"
    if len(body) > MAX_OUTPUT:
        body = body[:MAX_OUTPUT] + f"\n…（已截断，原长 {len(body)} 字符）"
    return {"ok": code == 0, "output": body, "code": code, "cwd": workspace.display(cwd), "error": ""}
