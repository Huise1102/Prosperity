"""探活与运行概览。"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter

from ..core.config import load_settings
from ..providers import probe
from ..store.db import get_store

router = APIRouter()
STARTED_AT = time.time()


@router.get("/health")
async def health(refresh: bool = False) -> dict:
    settings = load_settings()
    store = get_store()

    async def one(cfg) -> dict:
        h = await probe(cfg, force=refresh)
        return {
            "provider": cfg.provider_id,
            "label": cfg.provider_label,
            "kind": cfg.kind,
            "base_url": cfg.base_url,
            "ok": h.ok,
            "latency_ms": h.latency_ms,
            "models": h.models,
            "detail": h.detail,
        }

    seen: dict[str, dict] = {}
    for cfg in settings.ordered():
        if cfg.provider_id in seen:
            continue
        seen[cfg.provider_id] = await one(cfg)

    return {
        "ok": all(v["ok"] for v in seen.values()),
        "uptime_s": round(time.time() - STARTED_AT, 1),
        "default_model": settings.default_model_id,
        "providers": list(seen.values()),
        "store": store.stats(),
    }
