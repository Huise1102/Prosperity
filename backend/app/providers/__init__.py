"""Provider 注册表 + 探活缓存（按 base_url 缓存，避免每个模型都打一次）。"""

from __future__ import annotations

import time

from ..core.config import ModelConfig
from .base import Health, Provider
from .ollama_native import OllamaNativeProvider
from .openai_compat import OpenAICompatProvider

HEALTH_TTL = 10.0

_instances: dict[str, Provider] = {}
_health: dict[tuple[str, str], tuple[float, Health]] = {}


def get_provider(cfg: ModelConfig) -> Provider:
    provider = _instances.get(cfg.id)
    if provider is None:
        cls = OllamaNativeProvider if cfg.kind == "ollama-native" else OpenAICompatProvider
        provider = cls(cfg)
        _instances[cfg.id] = provider
    return provider


async def probe(cfg: ModelConfig, *, force: bool = False) -> Health:
    # 远程 API 没填 key：直接判未配置，不发请求（省一次 401 和一轮等待）
    if cfg.kind == "openai-compat" and cfg.api_key == "":
        return Health(ok=False, detail="未配置 api_key：在 .env 里填对应的 key 后重启")

    key = (cfg.kind, cfg.base_url)
    now = time.monotonic()
    cached = _health.get(key)
    if cached and not force and now - cached[0] < HEALTH_TTL:
        return cached[1]
    result = await get_provider(cfg).health()
    _health[key] = (now, result)
    return result


async def aclose_all() -> None:
    for provider in list(_instances.values()):
        await provider.aclose()
    _instances.clear()
    _health.clear()


async def invalidate() -> None:
    """配置变更后清 provider 实例与探活缓存（异步关闭旧连接）。"""
    await aclose_all()
