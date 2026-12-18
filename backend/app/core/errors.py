"""错误模型：把上游的原始错误翻成前端能直接看懂的话。"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx


@dataclass(slots=True)
class Fault(Exception):
    code: str
    message: str
    detail: str = ""
    hint: str = ""

    def __str__(self) -> str:  # pragma: no cover - 仅日志用
        return f"[{self.code}] {self.message}"


def _short(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + " …"


def _connect_hint(exc: httpx.HTTPError) -> str:
    """连不上时按端口给具体处方：三套后端的排障动作完全不同。"""
    url = ""
    request = getattr(exc, "request", None)
    if request is not None:
        url = str(request.url)
    if ":11434" in url:
        return "Ollama 没在跑：开一个终端执行 ollama serve，或在托盘里启动 Ollama"
    if ":18000" in url:
        return "AutoDL 隧道没起：实例要先开机，再另开终端跑 scripts/tunnel.ps1"
    return "服务没起，或地址/端口写错了"


def from_httpx(exc: httpx.HTTPError, cfg_label: str) -> Fault:
    """把 httpx 异常翻成带 hint 的 Fault。"""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        body = _short(exc.response.text)
        lowered = body.lower()
        if status == 404 or "model not found" in lowered or "model_not_found" in lowered:
            return Fault(
                "upstream_model_not_found",
                f"{cfg_label} 上找不到这个模型",
                body,
                "用 GET /v1/models 看实际模型名，改 models.yaml 里的 model",
            )
        if status in (401, 403):
            return Fault("upstream_auth", f"{cfg_label} 鉴权失败", body,
                         "检查 api_key；本地服务没设 key 时填 EMPTY")
        if status == 400 and "max_tokens" in lowered:
            return Fault("upstream_context", f"{cfg_label} 拒绝了请求：长度超限", body,
                         "调小 max_tokens 或缩短历史；context_window 必须等于部署值")
        if status == 400 and "stream" in lowered:
            return Fault("upstream_bad_request", f"{cfg_label} 拒绝了请求", body,
                         "常见原因：stream=false 时带了 stream_options")
        return Fault("upstream_http", f"{cfg_label} 返回 HTTP {status}", body,
                     "错误原文见 detail")
    if isinstance(exc, httpx.ConnectError):
        return Fault("upstream_unreachable", f"连不上 {cfg_label}", repr(exc), _connect_hint(exc))
    if isinstance(exc, httpx.ReadTimeout):
        return Fault("upstream_timeout", f"{cfg_label} 读超时", repr(exc),
                     "模型在思考或卡住；确认 ollama 的 num_ctx / vLLM 是否过载")
    return Fault("upstream_error", f"{cfg_label} 请求失败", repr(exc))


def parse_ollama_error(body: str) -> str:
    """Ollama 的错误通常是 {"error": "..."}。"""
    try:
        data = json.loads(body)
    except Exception:
        return body
    if isinstance(data, dict) and data.get("error"):
        return str(data["error"])
    return body
