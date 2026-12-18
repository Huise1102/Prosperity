"""Ollama 本地服务进程管理：图形化启动/停止本机 Ollama 服务。

设计（与 tunnel.py 对齐）：
- subprocess 常驻 spawn `ollama serve`，并内嵌自动重连（进程退出后等 5 秒重来）。
- 状态判定：进程存活 + 本地端口 11434 可连通（TCP 握手）双重确认。
- 支持 start / stop / status，进程持有 Popen 引用。

在 Windows 上，Ollama 安装后 `ollama` CLI 通常已在 PATH（安装目录），
也可能装在 %LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe，这里做兜底查找。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

OLLAMA_PORT = 11434
HOST = "127.0.0.1"


def _ollama_candidates() -> list[str]:
    """返回可尝试的 ollama 可执行文件路径（含命令行裸名兜底）。"""
    cands: list[str] = []

    def push(p: str) -> None:
        if p not in cands:
            cands.append(p)

    # 1. PATH 里的 ollama
    in_path = shutil.which("ollama")
    if in_path:
        push(in_path)

    # 2. Windows 常见安装位置
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        push(str(Path(local) / "Programs" / "Ollama" / "ollama.exe"))
        push(str(Path(local) / "Programs" / "Ollama" / "ollama app.exe"))

    prog = os.environ.get("ProgramFiles", "")
    if prog:
        push(str(Path(prog) / "Ollama" / "ollama.exe"))

    # 3. 命令行裸名兜底（依赖系统 PATH）
    push("ollama")

    return cands


def _find_ollama() -> str | None:
    for c in _ollama_candidates():
        if os.path.isabs(c) and Path(c).is_file():
            return c
        if not os.path.isabs(c) and shutil.which(c):
            return c
    return shutil.which("ollama") or "ollama"


def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    """TCP 握手探测本地端口是否在监听。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class _Ollama:
    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._started_at: float | None = None
        self._last_error: str | None = None
        self._exe: str | None = None

    def _run_loop(self, exe: str) -> None:
        cmd = [exe, "serve"]
        while not self._stop_evt.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as e:
                self._last_error = f"无法启动 Ollama：{e}"
                return
            with self._lock:
                self._proc = proc
            code = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            if self._stop_evt.is_set():
                break
            self._last_error = f"Ollama 进程退出（exit {code}），5 秒后重连…"
            self._stop_evt.wait(5)

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": True, "running": True, "note": "Ollama 已在运行"}
        exe = _find_ollama()
        self._exe = exe
        self._stop_evt.clear()
        self._last_error = None
        self._started_at = time.time()
        self._thread = threading.Thread(
            target=self._run_loop, args=(exe,), daemon=True, name="ollama-serve"
        )
        self._thread.start()
        # 给 ollama serve 一点时间监听端口
        deadline = time.time() + 8
        while time.time() < deadline:
            if _port_open(HOST, OLLAMA_PORT):
                return {"ok": True, "running": True, "note": "Ollama 服务已就绪"}
            if self._last_error and "无法启动" in self._last_error:
                break
            time.sleep(0.3)
        return {
            "ok": True,
            "running": False,
            "connecting": True,
            "note": "Ollama 进程已启动，但端口尚未就绪（请确认未装托盘版冲突，或稍后再试）",
        }

    def stop(self) -> dict[str, Any]:
        self._stop_evt.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
        return {"ok": True, "running": False}

    def status(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
        running = proc is not None and proc.poll() is None
        port_up = _port_open(HOST, OLLAMA_PORT)
        return {
            "running": running,
            "connected": port_up,
            "pid": proc.pid if running else None,
            "port": OLLAMA_PORT,
            "exe": self._exe or _find_ollama(),
            "started_at": self._started_at,
            "last_error": self._last_error,
        }


_ollama = _Ollama()


def get_ollama() -> _Ollama:
    return _ollama
