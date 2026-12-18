"""SSH 隧道进程管理：把远端 vLLM 的 127.0.0.1:8000 映射到本地 18000。

设计：
- 用 subprocess 常驻 spawn `ssh -N -g -L ...` 进程，并内嵌自动重连（断了重来），
  替代 scripts/tunnel.ps1（浏览器 + 桌面壳都能用，且不依赖 PowerShell）。
- 进程持有 Popen 引用，支持 start / stop / status。
- 状态判定：进程存活 + 本地端口可连通（TCP 握手）双重确认。

连接信息从 .env（AUTODL_SSH_HOST / AUTODL_SSH_PORT）读取，与 tunnel.ps1 一致。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]

LOCAL_PORT = 18000
REMOTE_PORT = 8000


def _load_env() -> dict[str, str]:
    """读 .env，返回补充后的环境变量字典（已存在的环境变量优先）。"""
    env = dict(os.environ)
    envfile = REPO_ROOT / ".env"
    if envfile.is_file():
        for raw in envfile.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in env:
                env[key] = value
    return env


def _ssh_host_port() -> tuple[str | None, str | None]:
    env = _load_env()
    return env.get("AUTODL_SSH_HOST"), env.get("AUTODL_SSH_PORT")


def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    """TCP 握手探测本地端口是否在监听。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class _Tunnel:
    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._started_at: float | None = None
        self._last_error: str | None = None

    def _run_loop(self, host: str, port: str) -> None:
        """内嵌自动重连循环：ssh 断开后等 5 秒重来，直到 stop。"""
        local = str(LOCAL_PORT)
        remote = str(REMOTE_PORT)
        cmd = [
            "ssh", "-N", "-g",
            "-L", f"{local}:127.0.0.1:{remote}",
            f"root@{host}",
            "-p", port,
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
        ]
        while not self._stop_evt.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as e:
                self._last_error = f"无法启动 ssh：{e}"
                return
            with self._lock:
                self._proc = proc
            code = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            if self._stop_evt.is_set():
                break
            if code == 0:
                break
            self._last_error = f"隧道断开（exit {code}），5 秒后重连…"
            self._stop_evt.wait(5)

    def start(self) -> dict[str, Any]:
        host, port = _ssh_host_port()
        if not host or not port:
            return {"ok": False, "error": "缺少 AUTODL_SSH_HOST / AUTODL_SSH_PORT，请在 .env 里填好"}
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": True, "running": True, "note": "隧道已在运行"}
        self._stop_evt.clear()
        self._last_error = None
        self._started_at = time.time()
        self._thread = threading.Thread(
            target=self._run_loop, args=(host, port), daemon=True, name="ssh-tunnel"
        )
        self._thread.start()
        # 给 ssh 一点时间建立连接（首次可能要输密码/密钥，或主机密钥确认）
        deadline = time.time() + 8
        while time.time() < deadline:
            if _port_open("127.0.0.1", LOCAL_PORT):
                return {"ok": True, "running": True, "note": "隧道已连通"}
            if self._last_error and "无法启动" in self._last_error:
                break
            time.sleep(0.3)
        # 未立即连通：可能 ssh 在等密码输入（无 pty 时通常会失败），返回状态但不报死
        return {"ok": True, "running": False, "connecting": True,
                "note": "隧道进程已启动，但端口尚未连通（首次连接可能需要密码/密钥，请确认无密码登录已配置）"}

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
        host, port = _ssh_host_port()
        port_up = _port_open("127.0.0.1", LOCAL_PORT)
        return {
            "running": running,
            "connected": port_up,
            "pid": proc.pid if running else None,
            "local_port": LOCAL_PORT,
            "remote_port": REMOTE_PORT,
            "ssh_host": host,
            "ssh_port": port,
            "started_at": self._started_at,
            "last_error": self._last_error,
        }


_tunnel = _Tunnel()


def get_tunnel() -> _Tunnel:
    return _tunnel
