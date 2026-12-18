"""语音识别接口：右侧「语音输入」用。

优先使用本地开源模型 SenseVoice（阿里通义实验室 FunAudioLLM，Apache-2.0，可商用），
通过 FunASR 框架推理，完全离线、不调 API、音频不出本机。

若本地未安装 funasr / 未下载模型，则回退到云端 DashScope 的 fun-asr-realtime
（base64 直传），保证语音输入始终可用。

配置（可选，仅云端回退时需要）：
  DASHSCOPE_API_KEY 或 ALIYUN_DASHSCOPE_API_KEY —— Model Studio 的 API Key。
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading

import httpx
from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()

# 云端回退用 key（可选）
_API_KEY = os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("ALIYUN_DASHSCOPE_API_KEY") or ""

# DashScope 回退端点（Model Studio，北京地域）
ASR_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
CLOUD_MODEL = "fun-asr-realtime"

# 本地 SenseVoice
LOCAL_MODEL_ID = "iic/SenseVoiceSmall"

MAX_BYTES = 5 * 1024 * 1024  # 音频上限 5MB


# ─────────────────────────────────────────────────────────────────────────────
# 本地 SenseVoice 懒加载单例
# ─────────────────────────────────────────────────────────────────────────────

class _LocalASR:
    """懒加载 SenseVoice，线程安全，首次调用时加载模型。"""

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self._state = "unloaded"  # unloaded | loading | ready | failed
        self._error = ""

    def _load(self) -> None:
        # 在锁内加载，避免并发重复加载
        with self._lock:
            if self._state in ("ready", "loading"):
                return
            self._state = "loading"
            self._error = ""
            try:
                from funasr import AutoModel  # 延迟导入，未安装时报错

                self._model = AutoModel(
                    model=LOCAL_MODEL_ID,
                    device="cpu",
                    disable_update=True,  # 禁止联网更新，纯本地
                )
                self._state = "ready"
            except Exception as exc:  # noqa: BLE001
                self._state = "failed"
                self._error = str(exc)

    def transcribe(self, wav_bytes: bytes) -> dict:
        """识别 WAV 字节，返回 {"ok", "text", "error"}。首次调用会触发加载。"""
        # 触发懒加载（锁内幂等）
        if self._state == "unloaded":
            self._load()

        if self._state == "loading":
            # 首次加载中，等待完成（加载可能几十秒）
            with self._lock:
                pass  # 等加载锁释放

        if self._state == "failed":
            return {
                "ok": False,
                "text": "",
                "error": f"本地 SenseVoice 加载失败：{self._error}",
            }

        if self._state != "ready" or self._model is None:
            return {"ok": False, "text": "", "error": "本地 SenseVoice 尚未就绪"}

        # 写入临时 wav 文件（funasr 需要文件路径或 numpy 数组，文件路径最稳）
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                f.write(wav_bytes)
                tmp_path = f.name

            from funasr.utils.postprocess_utils import rich_transcription_postprocess

            res = self._model.generate(input=tmp_path, language="auto", use_itn=True)
            raw = res[0].get("text", "") if res else ""
            text = rich_transcription_postprocess(raw) if raw else ""
            text = text.strip()
            if not text:
                return {"ok": False, "text": "", "error": "识别结果为空（可能没听清，请重试）"}
            return {"ok": True, "text": text, "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "error": f"本地识别出错：{exc}"}
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


_local = _LocalASR()


def _funasr_available() -> bool:
    try:
        import funasr  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


# ─────────────────────────────────────────────────────────────────────────────
# 云端 DashScope 回退
# ─────────────────────────────────────────────────────────────────────────────


async def _cloud_transcribe(raw: str, mime: str) -> dict:
    if not _API_KEY:
        return {"ok": False, "text": "", "error": "本地模型未安装，且未配置 DASHSCOPE_API_KEY 做云端回退"}

    fmt = mime.split("/")[-1]
    if fmt not in ("wav", "mp3", "opus", "ogg", "flac", "aac", "m4a"):
        fmt = "wav"

    body = {
        "model": CLOUD_MODEL,
        "input": {
            "messages": [
                {"role": "user", "content": [{"audio": f"data:{mime};base64,{raw}"}]}
            ]
        },
        "parameters": {"format": fmt, "vad_enabled": True},
        "resources": [],
    }
    headers = {
        "Authorization": f"Bearer {_API_KEY}",
        "Content-Type": "application/json",
        "X-DashScope-SSE": "disable",
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(ASR_URL, headers=headers, json=body)
    except httpx.HTTPError as exc:
        return {"ok": False, "text": "", "error": f"请求 DashScope 失败：{exc}"}

    if resp.status_code != 200:
        return {"ok": False, "text": "", "error": f"识别失败（HTTP {resp.status_code}）：{resp.text[:300]}"}

    try:
        payload = resp.json()
    except json.JSONDecodeError:
        return {"ok": False, "text": "", "error": f"识别结果不是合法 JSON：{resp.text[:300]}"}

    text = _extract_text(payload)
    if not text:
        return {"ok": False, "text": "", "error": "识别结果为空（可能没听清，请重试）"}
    return {"ok": True, "text": text, "error": ""}


def _extract_text(payload: dict) -> str:
    try:
        out = payload.get("output", {})
        for choice in out.get("choices", []) or []:
            msg = choice.get("message", {})
            for c in msg.get("content", []) or []:
                if isinstance(c, dict) and c.get("text"):
                    return c["text"]
        if isinstance(out.get("text"), str) and out["text"]:
            return out["text"]
        res = out.get("result")
        if isinstance(res, dict) and res.get("text"):
            return res["text"]
    except Exception:  # noqa: BLE001
        pass
    return _deep_text(payload)


def _deep_text(node) -> str:
    if isinstance(node, dict):
        t = node.get("text")
        if isinstance(t, str) and t:
            return t
        for v in node.values():
            r = _deep_text(v)
            if r:
                return r
    elif isinstance(node, list):
        for v in node:
            r = _deep_text(v)
            if r:
                return r
    return ""


# ─────────────────────────────────────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────────────────────────────────────


class AsrRequest(BaseModel):
    audio: str  # base64 编码的音频数据（不带 data: 前缀）
    mime: str = "audio/wav"


@router.get("/asr/status")
async def asr_status() -> dict:
    return {
        "local": _funasr_available(),
        "local_model": LOCAL_MODEL_ID,
        "cloud_configured": bool(_API_KEY),
        "mode": "local" if _funasr_available() else ("cloud" if _API_KEY else "none"),
    }


@router.post("/asr")
async def transcribe(req: AsrRequest) -> dict:
    raw = req.audio
    if not raw:
        return {"ok": False, "text": "", "error": "音频数据为空"}
    try:
        data = base64.b64decode(raw, validate=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "", "error": f"音频 base64 解码失败：{exc}"}
    if len(data) > MAX_BYTES:
        return {"ok": False, "text": "", "error": f"音频过大（{len(data)} 字节 > {MAX_BYTES}）"}

    mime = req.mime if req.mime.startswith("audio/") else "audio/wav"

    # 优先本地 SenseVoice
    if _funasr_available():
        result = _local.transcribe(data)
        # 本地失败（如模型加载失败）时，若有云 key 则回退云端
        if not result["ok"] and _API_KEY:
            cloud = await _cloud_transcribe(raw, mime)
            if cloud["ok"]:
                return cloud
        return result

    # 无本地，走云端回退
    return await _cloud_transcribe(raw, mime)
