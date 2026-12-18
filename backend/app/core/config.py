"""配置装载：models.yaml + .env → 强类型 ModelConfig。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
VALID_KINDS = {"ollama-native", "openai-compat"}


class ConfigError(RuntimeError):
    """配置错误：启动即失败，不留到第一次对话。"""


def load_dotenv(path: Path) -> None:
    """极简 .env 读取（不引 python-dotenv）。已存在的环境变量优先。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _interp(value: Any, where: str) -> Any:
    """支持 ${VAR} 与 ${VAR:-默认值}；缺失且无默认值 → 启动失败并指明位置。"""
    if isinstance(value, str):
        def sub(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            env = os.environ.get(name)
            if env not in (None, ""):
                return env
            if default is not None:
                return default
            raise ConfigError(f"{where}: 引用了环境变量 ${{{name}}}，但它没设置且没有默认值")
        return _VAR_RE.sub(sub, value)
    if isinstance(value, dict):
        return {k: _interp(v, f"{where}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [_interp(v, f"{where}[{i}]") for i, v in enumerate(value)]
    return value


@dataclass(slots=True)
class ModelConfig:
    id: str                       # 逻辑别名，前端只认这个
    model: str                    # 后端真实模型名
    label: str
    provider_id: str
    provider_label: str
    kind: str
    base_url: str
    api_key: str = "EMPTY"
    context_window: int = 8192
    temperature: float = 0.7
    max_tokens: int = 4096
    keep_alive: str = "30m"
    thinking: bool = False
    timeout: float = 120.0
    system_prompt: str | None = None
    extra_body: dict[str, Any] = field(default_factory=dict)
    tools: bool = False           # 是否把工具清单交给这个模型（不是所有后端都支持）
    max_steps: int = 100          # ReAct 最多几步（含最后一次不调工具的回答）
    start_command: str = ""       # 本地服务启动命令（provider 级；设置页可改）
    start_cwd: str = ""           # 启动命令的工作目录


@dataclass(slots=True)
class Settings:
    default_model_id: str
    models: dict[str, ModelConfig]
    db_path: Path

    def get(self, model_id: str) -> ModelConfig:
        try:
            return self.models[model_id]
        except KeyError:
            raise ConfigError(
                f"未知模型 {model_id!r}，可选：{', '.join(sorted(self.models))}"
            ) from None

    def ordered(self) -> list[ModelConfig]:
        """按 YAML 声明顺序返回，保证前端分组顺序稳定。"""
        return list(self.models.values())


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _effective_raw(config_path: str | Path | None) -> dict[str, Any]:
    """models.yaml 与用户覆盖层合并后的原始字典。

    只有当使用默认的 models.yaml（未指定 HARNESS_CONFIG / config_path）时，
    才应用用户覆盖层（data/models.user.yaml）；显式指定了配置文件则直接用它
    （用于测试/临时环境，避免真实 user 层污染）。
    """
    explicit = config_path or os.environ.get("HARNESS_CONFIG")
    if explicit:
        path = Path(explicit)
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    try:
        from .userconfig import merged_text, USER_CONFIG_PATH

        if USER_CONFIG_PATH.is_file():
            return yaml.safe_load(merged_text()) or {}
    except Exception:
        # userconfig 依赖失败时退回纯模板，不阻塞启动
        pass
    path = REPO_ROOT / "models.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=1)
def load_settings(config_path: str | Path | None = None) -> Settings:
    load_dotenv(REPO_ROOT / ".env")
    path = Path(config_path or os.environ.get("HARNESS_CONFIG") or REPO_ROOT / "models.yaml")
    if not path.is_file():
        raise ConfigError(f"找不到配置文件：{path}")

    raw = _effective_raw(config_path)
    providers = raw.get("providers") or []
    if not providers:
        raise ConfigError(f"{path}: providers 为空")

    models: dict[str, ModelConfig] = {}
    for pi, p in enumerate(providers):
        pid = p.get("id") or f"provider{pi}"
        where = f"providers[{pid}]"
        kind = p.get("kind")
        if kind not in VALID_KINDS:
            raise ConfigError(f"{where}.kind 必须是 {sorted(VALID_KINDS)} 之一，实际是 {kind!r}")

        base_url = _interp(p.get("base_url"), f"{where}.base_url")
        api_key = _interp(p.get("api_key", "EMPTY"), f"{where}.api_key")
        label = p.get("label") or pid

        for mi, m in enumerate(p.get("models") or []):
            mwhere = f"{where}.models[{mi}]"
            mid = m.get("id")
            if not mid:
                raise ConfigError(f"{mwhere} 缺少 id")
            if mid in models:
                raise ConfigError(f"模型 id 重复：{mid}")
            real_model = _interp(m.get("model"), f"{mwhere}.model")
            models[mid] = ModelConfig(
                id=mid,
                model=str(real_model),
                label=m.get("label") or str(real_model),
                provider_id=pid,
                provider_label=label,
                kind=kind,
                base_url=str(base_url),
                api_key=str(api_key),
                context_window=_as_int(m.get("context_window"), 8192),
                temperature=_as_float(m.get("temperature"), 0.7),
                max_tokens=_as_int(m.get("max_tokens"), 4096),
                keep_alive=str(m.get("keep_alive") or p.get("keep_alive") or "30m"),
                thinking=bool(m.get("thinking", False)),
                timeout=_as_float(m.get("timeout") or p.get("timeout"), 120.0),
                system_prompt=m.get("system_prompt"),
                extra_body=_interp(m.get("extra_body") or {}, f"{mwhere}.extra_body"),
                tools=bool(m.get("tools", False)),
                max_steps=max(1, _as_int(m.get("max_steps"), 100)),
                start_command=str(_interp(p.get("start_command") or "", f"{where}.start_command")),
                start_cwd=str(_interp(p.get("start_cwd") or "", f"{where}.start_cwd")),
            )

    default_id = raw.get("default") or next(iter(models))
    if default_id not in models:
        raise ConfigError(f"default={default_id!r} 不在 models 列表里")

    db_path = Path(os.environ.get("HARNESS_DB") or REPO_ROOT / "data" / "harness.db")
    return Settings(default_model_id=default_id, models=models, db_path=db_path)


def reload_settings() -> Settings:
    """模型配置被用户增删改后调用：清 lru 缓存，重新解析。"""
    load_settings.cache_clear()
    return load_settings()
