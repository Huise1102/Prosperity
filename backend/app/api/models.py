"""模型清单：把配置、探活结果、探测到的真实模型名/窗口合到一处给前端。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from ..core.config import load_settings
from ..providers import probe

router = APIRouter()


@router.get("/models")
async def list_models(refresh: bool = False) -> dict:
    settings = load_settings()
    configs = settings.ordered()

    async def probe_one(cfg):
        return await probe(cfg, force=refresh)

    results = await asyncio.gather(*(probe_one(c) for c in configs), return_exceptions=True)

    models = []
    for cfg, health in zip(configs, results):
        if isinstance(health, BaseException):
            models.append(_row(cfg, False, [], f"探活异常：{health}", 0, None))
            continue
        mismatch = bool(health.models) and cfg.model not in health.models
        detail = health.detail
        if not detail and mismatch:
            shown = ", ".join(health.models[:5])
            detail = f"配置的 model={cfg.model} 不在后端列表里，实际可用：{shown}"
        # 后端活着但没这个模型 → 仍然选不了，标 down 才不会让人以为能直接聊
        models.append(_row(cfg, health.ok and not mismatch, health.models, detail, health.latency_ms,
                           health.max_model_len))

    return {"default": settings.default_model_id, "models": models}


def _row(cfg, ok: bool, available: list[str], detail: str, latency_ms: int,
         max_model_len: int | None) -> dict:
    # 窗口取值优先级：后端探测值 > 配置值 > 默认
    window = max_model_len or cfg.context_window
    return {
        "id": cfg.id,
        "label": cfg.label,
        "group": cfg.provider_label,
        "provider": cfg.provider_id,
        "kind": cfg.kind,
        "model": cfg.model,
        "status": "up" if ok else "down",
        "latency_ms": latency_ms,
        "context_window": window,
        "context_window_configured": cfg.context_window,
        "context_window_source": "probe" if max_model_len else "config",
        "thinking": cfg.thinking,
        "tools": cfg.tools,
        "detail": detail,
        "available_models": available[:10],
    }
