"""模型配置 CRUD：让用户在设置页图形化增删改 provider / model，无需手改 models.yaml。

数据流：用户改动 → userconfig 写 data/models.user.yaml → reload_settings + invalidate →
       /api/models 下次读到合并后的最新清单。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..core import userconfig
from ..core.config import ConfigError, ModelConfig, load_settings, reload_settings
from ..providers import get_provider, invalidate

router = APIRouter()


# ── 请求体 ──────────────────────────────────────────────────────────


class ProviderIn(BaseModel):
    id: str
    label: str
    kind: str = Field(default="openai-compat", description="openai-compat | ollama-native")
    base_url: str
    api_key: str = "EMPTY"
    timeout: float | None = None
    keep_alive: str | None = None
    start_command: str | None = None
    start_cwd: str | None = None


class ModelIn(BaseModel):
    id: str
    model: str
    label: str
    context_window: int = 8192
    temperature: float = 0.7
    max_tokens: int = 4096
    thinking: bool = False
    tools: bool = False
    max_steps: int = 100
    system_prompt: str | None = None
    extra_body: dict[str, Any] | None = None


class ModelPatch(BaseModel):
    label: str | None = None
    model: str | None = None
    context_window: int | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    thinking: bool | None = None
    tools: bool | None = None
    max_steps: int | None = None
    system_prompt: str | None = None


class TestIn(BaseModel):
    kind: str = "openai-compat"
    base_url: str
    api_key: str = "EMPTY"


# ── 辅助 ──────────────────────────────────────────────────────────


def _mask_key(key: str) -> str:
    if not key or key == "EMPTY":
        return ""
    if len(key) <= 8:
        return "••••••••"
    return key[:4] + "••••" + key[-4:]


def _provider_view(
    cfg_provider_id: str,
    kind: str,
    label: str,
    base_url: str,
    api_key: str,
    start_command: str = "",
    start_cwd: str = "",
) -> dict[str, Any]:
    return {
        "id": cfg_provider_id,
        "label": label,
        "kind": kind,
        "base_url": base_url,
        "api_key_masked": _mask_key(api_key),
        "has_key": bool(api_key) and api_key != "EMPTY",
        "start_command": start_command,
        "start_cwd": start_cwd,
    }


def _settings_snapshot():
    return load_settings()


def _buckets():
    """按接入方式归类 provider：api / local / cloud。"""
    s = _settings_snapshot()
    buckets: dict[str, list[dict[str, Any]]] = {"api": [], "local": [], "cloud": []}
    seen: dict[str, dict[str, Any]] = {}
    for cfg in s.ordered():
        if cfg.provider_id in seen:
            continue
        pid = cfg.provider_id
        if pid == "local" or cfg.kind == "ollama-native":
            bucket = "local"
        elif pid == "api":
            bucket = "api"
        else:
            bucket = "cloud"
        view = _provider_view(
            pid, cfg.kind, cfg.provider_label, cfg.base_url, cfg.api_key,
            cfg.start_command, cfg.start_cwd,
        )
        seen[pid] = view
        buckets[bucket].append(view)
    return buckets, s


# ── 端点 ──────────────────────────────────────────────────────────


@router.get("/modelcfg")
async def get_config() -> dict[str, Any]:
    """完整配置视图：三路 provider + 各自模型 + 默认 id + 当前 default。"""
    s = _settings_snapshot()
    buckets, _ = _buckets()

    models_by_provider: dict[str, list[dict[str, Any]]] = {}
    for cfg in s.ordered():
        row = {
            "id": cfg.id,
            "model": cfg.model,
            "label": cfg.label,
            "context_window": cfg.context_window,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "thinking": cfg.thinking,
            "tools": cfg.tools,
            "max_steps": cfg.max_steps,
            "system_prompt": cfg.system_prompt,
        }
        models_by_provider.setdefault(cfg.provider_id, []).append(row)

    for bucket in buckets.values():
        for p in bucket:
            p["models"] = models_by_provider.get(p["id"], [])

    return {
        "default": s.default_model_id,
        "buckets": buckets,
    }


@router.post("/modelcfg/provider")
async def upsert_provider(body: ProviderIn) -> dict[str, Any]:
    if body.kind not in {"openai-compat", "ollama-native"}:
        raise HTTPException(400, "kind 必须是 openai-compat 或 ollama-native")
    if not body.base_url.strip():
        raise HTTPException(400, "base_url 不能为空")
    userconfig.upsert_provider(
        provider_id=body.id,
        label=body.label,
        kind=body.kind,
        base_url=body.base_url.strip(),
        api_key=body.api_key,
        timeout=body.timeout,
        keep_alive=body.keep_alive,
        start_command=body.start_command,
        start_cwd=body.start_cwd,
    )
    reload_settings()
    await invalidate()
    return {"ok": True}


@router.delete("/modelcfg/provider/{provider_id}")
async def remove_provider(provider_id: str) -> dict[str, Any]:
    userconfig.delete_provider(provider_id)
    reload_settings()
    await invalidate()
    return {"ok": True}


@router.post("/modelcfg/provider/{provider_id}/model")
async def add_model(provider_id: str, body: ModelIn) -> dict[str, Any]:
    userconfig.add_model(
        provider_id,
        model_id=body.id,
        model=body.model,
        label=body.label,
        context_window=body.context_window,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
        thinking=body.thinking,
        tools=body.tools,
        max_steps=body.max_steps,
        system_prompt=body.system_prompt,
        extra_body=body.extra_body,
    )
    reload_settings()
    await invalidate()
    return {"ok": True}


@router.patch("/modelcfg/provider/{provider_id}/model")
async def update_model(provider_id: str, model_id: str, body: ModelPatch) -> dict[str, Any]:
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if not patch:
        raise HTTPException(400, "没有要更新的字段")
    result = userconfig.update_model(provider_id, model_id, patch)
    if result is None:
        raise HTTPException(404, f"模型 {model_id} 不存在")
    reload_settings()
    await invalidate()
    return {"ok": True, "model": result}


@router.delete("/modelcfg/provider/{provider_id}/model")
async def delete_model(provider_id: str, model_id: str) -> dict[str, Any]:
    userconfig.delete_model(provider_id, model_id)
    reload_settings()
    await invalidate()
    return {"ok": True}


@router.post("/modelcfg/default")
async def set_default(body: dict[str, str]) -> dict[str, Any]:
    model_id = body.get("model_id", "")
    if not model_id:
        raise HTTPException(400, "model_id 不能为空")
    s = _settings_snapshot()
    if model_id not in s.models:
        raise HTTPException(404, f"模型 {model_id} 不存在")
    userconfig.set_default(model_id)
    reload_settings()
    return {"ok": True, "default": model_id}


@router.post("/modelcfg/reset")
async def reset_config() -> dict[str, Any]:
    userconfig.reset_user()
    reload_settings()
    await invalidate()
    return {"ok": True}


@router.post("/modelcfg/test")
async def test_connection(body: TestIn) -> dict[str, Any]:
    """测试一个尚未保存的 provider（url + key），返回延迟与可用模型列表。"""
    if body.kind not in {"openai-compat", "ollama-native"}:
        raise HTTPException(400, "kind 必须是 openai-compat 或 ollama-native")
    cfg = ModelConfig(
        id="__test__",
        model="__test__",
        label="测试",
        provider_id="__test__",
        provider_label="测试连接",
        kind=body.kind,
        base_url=body.base_url.strip(),
        api_key=body.api_key,
    )
    try:
        # 直接建独立 provider 探活，不写全局 _health 缓存，避免污染真实 provider 的探活结果
        provider = get_provider(cfg)
        h = await provider.health()
        await provider.aclose()
    except ConfigError as e:
        raise HTTPException(400, str(e)) from e
    return {
        "ok": h.ok,
        "latency_ms": h.latency_ms,
        "models": h.models,
        "detail": h.detail,
        "max_model_len": h.max_model_len,
    }
