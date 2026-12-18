"""本地模型服务进程管理：按 provider 上配置的启动命令拉起/停止本地推理服务。

设计：
- **命令来自配置**：provider 上写 `start_command` 与 `start_cwd`，不把任何机器路径硬编码进代码；
  设置页「编辑接入点」里可改，改完立即生效。
- **一个接入点一个进程**：同一 provider 重复点启动不会起第二份；端口已被外部占用时直接提示。
- **状态三重判断**：配置了命令 / 本进程仍存活 / 目标端口可连通（TCP 握手）。
  模型加载慢，端口没起来时状态是「启动中」而不是失败。
- **日志落盘**：输出写到 `data/logs/<provider>.log`，启动失败时可查。
- 关闭应用时只收掉自己启动的进程，不动用户手动起的服务。
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import load_settings

REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_DIR = REPO_ROOT / "data" / "logs"


def _endpoint(base_url: str) -> tuple[str, int]:
    """从 provider 的 base_url 里取 host/port，用于端口探活。"""
    parsed = urlparse(base_url or "")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return host, port


def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _provider(provider_id: str):
    """在合并后的配置里找该 provider 的第一条模型（provider 级字段在每条上都有一份）。"""
    try:
        settings = load_settings()
    except Exception:  # noqa: BLE001
        return None
    for cfg in settings.ordered():
        if cfg.provider_id == provider_id:
            return cfg
    return None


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


class _Service:
    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._provider: str = ""
        self._host: str = "127.0.0.1"
        self._port: int = 0
        self._command: str = ""
        self._cwd: str = ""
        self._started_at: float | None = None
        self._last_error: str | None = None
        self._log_path: Path | None = None
        self._lock = threading.Lock()

    def _log_tail(self, limit: int = 800) -> str:
        """取日志最后一段，启动失败时给前端一个可读原因。"""
        if not self._log_path or not self._log_path.is_file():
            return ""
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:].strip()

    def start(self, provider_id: str) -> dict[str, Any]:
        cfg = _provider(provider_id)
        if cfg is None:
            return {"ok": False, "error": f"接入点 {provider_id} 不存在"}
        command = (cfg.start_command or "").strip()
        if not command:
            return {"ok": False, "error": "未配置启动命令：点「编辑」填写启动命令与工作目录"}

        host, port = _endpoint(cfg.base_url)
        if _port_open(host, port):
            return {
                "ok": True,
                "running": False,
                "connected": True,
                "note": f"{host}:{port} 已有服务在运行（可能不是本应用启动的）",
            }

        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": True, "running": True, "note": "服务已在启动中"}

        cwd = Path(cfg.start_cwd).expanduser() if cfg.start_cwd else REPO_ROOT
        if not cwd.is_dir():
            return {"ok": False, "error": f"工作目录不存在：{cwd}"}

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / f"{provider_id}.log"
        try:
            log_file = log_path.open("ab", buffering=0)
        except OSError as exc:
            return {"ok": False, "error": f"无法写日志：{exc}"}

        if os.name == "nt":
            argv = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            argv = ["/bin/sh", "-c", command]
            flags = 0

        try:
            # 头部写一行分隔，方便同一个日志里区分多次启动
            log_file.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} start =====\n".encode())
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        except OSError as exc:
            log_file.close()
            return {"ok": False, "error": f"启动失败：{exc}"}
        finally:
            try:
                log_file.close()
            except OSError:
                pass

        with self._lock:
            self._proc = proc
            self._provider = provider_id
            self._host = host
            self._port = port
            self._command = command
            self._cwd = str(cwd)
            self._started_at = time.time()
            self._last_error = None
            self._log_path = log_path

        return {
            "ok": True,
            "running": True,
            "connected": False,
            "pid": proc.pid,
            "note": "服务进程已启动，模型加载中…（端口就绪后状态会变成已就绪）",
        }

    def stop(self, provider_id: str) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            owned = proc is not None and self._provider == provider_id
        if not owned:
            host, port = self._port_of(provider_id)
            if host and _port_open(host, port):
                return {
                    "ok": False,
                    "error": "该服务不是由本应用启动的，无法从界面停止，请到原终端关闭",
                }
            return {"ok": True, "running": False, "note": "服务未在本应用启动"}

        assert proc is not None
        _kill_tree(proc.pid)
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        with self._lock:
            self._proc = None
            self._provider = ""
            self._started_at = None
        return {"ok": True, "running": False, "connected": False}

    def _port_of(self, provider_id: str) -> tuple[str, int]:
        cfg = _provider(provider_id)
        if cfg is None:
            return "", 0
        return _endpoint(cfg.base_url)

    def status(self, provider_id: str) -> dict[str, Any]:
        cfg = _provider(provider_id)
        configured = bool(cfg and (cfg.start_command or "").strip())
        host, port = _endpoint(cfg.base_url) if cfg else ("", 0)
        with self._lock:
            proc = self._proc if self._provider == provider_id else None
            started_at = self._started_at if proc is not None else None
            command = self._command if proc is not None else ""
            cwd = self._cwd if proc is not None else ""
            last_error = self._last_error
            log_path = self._log_path

        running = proc is not None and proc.poll() is None
        if proc is not None and not running:
            code = proc.returncode
            last_error = last_error or f"服务进程已退出（exit {code}）"
        connected = bool(host) and _port_open(host, port)
        if not connected and running and not last_error:
            last_error = ""
        if running and not connected and log_path:
            # 启动几十秒还没监听，多半是模型加载慢或依赖报错，给日志尾部兜底
            tail = self._log_tail()
            if tail and ("Error" in tail or "Traceback" in tail or "错误" in tail):
                last_error = tail[-400:]

        return {
            "provider": provider_id,
            "configured": configured,
            "running": running,
            "connected": connected,
            "owned": running,
            "pid": proc.pid if running and proc is not None else None,
            "host": host,
            "port": port,
            "started_at": started_at,
            "command": command,
            "cwd": cwd,
            "last_error": last_error,
            "log": str(log_path) if log_path else "",
        }

    def stop_all(self) -> None:
        """应用退出时收掉自己启动的进程。"""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._provider = ""
        if proc is not None and proc.poll() is None:
            _kill_tree(proc.pid)


_service = _Service()


def get_service() -> _Service:
    return _service


def start(provider_id: str) -> dict[str, Any]:
    return _service.start(provider_id)


def stop(provider_id: str) -> dict[str, Any]:
    return _service.stop(provider_id)


def status(provider_id: str) -> dict[str, Any]:
    return _service.status(provider_id)


def stop_all() -> None:
    _service.stop_all()
