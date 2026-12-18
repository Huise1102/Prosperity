"""用户可写模型配置层：data/models.user.yaml 叠加在 models.yaml 之上。

设计（参考 ccswitch 等 agent 的「默认模板 + 用户覆盖」思路）：

- `models.yaml` 是随项目发布的默认模板（含 provider 与示例模型），用户不直接改它。
- `data/models.user.yaml` 是用户在设置页图形化增删改后的结果，只存「差异」：
    - `providers`：同 id 整体替换默认层的 provider（含 base_url / api_key / models 全量）；
    - 新 id 直接新增；想删掉默认 provider 时写入 `disabled: true`。
    - `default`：当前默认模型 id。
- 合并规则：user 层 provider 优先；被 disabled 的默认 provider 隐藏；默认层没有的 provider 追加。

这样：改坏了一键删掉 user 文件即回到默认；默认模板升级不影响用户自己的 provider。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import yaml

from .config import REPO_ROOT

USER_CONFIG_PATH = REPO_ROOT / "data" / "models.user.yaml"

_lock = threading.Lock()


def _load_user_raw() -> dict[str, Any]:
    if not USER_CONFIG_PATH.is_file():
        return {}
    try:
        data = yaml.safe_load(USER_CONFIG_PATH.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except yaml.YAMLError:
        # 用户文件写坏了：当作空，不回滚默认层的可用性
        return {}


def _load_base_raw() -> dict[str, Any]:
    """models.yaml 的原始字典（不经插值），便于 merge。"""
    path = REPO_ROOT / "models.yaml"
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _dump_user(data: dict[str, Any]) -> None:
    USER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    USER_CONFIG_PATH.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )


def _merged_raw() -> dict[str, Any]:
    """返回合并后的原始 dict（base + user 覆盖），结构与 models.yaml 一致。"""
    base = _load_base_raw()
    user = _load_user_raw()

    base_providers = {p.get("id"): p for p in base.get("providers") or [] if p.get("id")}
    user_providers = {p.get("id"): p for p in user.get("providers") or [] if p.get("id")}

    merged: dict[str, dict[str, Any]] = {}
    for pid, p in base_providers.items():
        merged[pid] = dict(p)

    for pid, p in user_providers.items():
        if p.get("disabled"):
            merged.pop(pid, None)  # 用户显式禁用 → 隐藏
            continue
        merged[pid] = dict(p)  # 整体替换

    providers = [merged[pid] for pid in merged]

    result: dict[str, Any] = {"providers": providers}
    default = user.get("default") or base.get("default")
    if default:
        result["default"] = default
    return result


def merged_text() -> str:
    """合并后的 YAML 文本（供 load_settings 解析，走与 models.yaml 相同的插值/校验路径）。"""
    return yaml.safe_dump(_merged_raw(), allow_unicode=True, sort_keys=False, default_flow_style=False)


# ── CRUD ─────────────────────────────────────────────────────────────


def list_user_providers() -> list[dict[str, Any]]:
    """用户层里显式声明的 provider 概览（不含默认层），供前端展示「哪些是自定义的」。"""
    return [dict(p) for p in (_load_user_raw().get("providers") or [])]


def _write_provider(pid: str, provider: dict[str, Any]) -> None:
    with _lock:
        data = _load_user_raw()
        providers = data.setdefault("providers", [])
        for i, p in enumerate(providers):
            if p.get("id") == pid:
                providers[i] = provider
                break
        else:
            providers.append(provider)
        _dump_user(data)


def upsert_provider(
    *,
    provider_id: str,
    label: str,
    kind: str,
    base_url: str,
    api_key: str = "EMPTY",
    timeout: float | None = None,
    keep_alive: str | None = None,
    start_command: str | None = None,
    start_cwd: str | None = None,
) -> dict[str, Any]:
    """新增或整体覆盖一个 provider（models 由后续 add_model 逐条管理，这里保留已有）。"""
    with _lock:
        data = _load_user_raw()
        providers = data.setdefault("providers", [])
        existing: dict[str, Any] | None = None
        for p in providers:
            if p.get("id") == provider_id:
                existing = p
                break

        # 保留该 provider 下已有的模型列表（如果调用方没传 models）
        models: list[Any] = []
        if existing:
            models = existing.get("models") or []
        elif provider_id in {p.get("id") for p in _load_base_raw().get("providers") or []}:
            models = _base_models_of(provider_id)

        provider: dict[str, Any] = {
            "id": provider_id,
            "label": label,
            "kind": kind,
            "base_url": base_url,
            "api_key": api_key,
            "models": models,
        }
        if timeout is not None:
            provider["timeout"] = timeout
        if keep_alive is not None:
            provider["keep_alive"] = keep_alive
        # 本地模型服务启动配置：传 None 表示沿用旧值，传空串表示清空
        if start_command is None and existing:
            start_command = existing.get("start_command")
        if start_cwd is None and existing:
            start_cwd = existing.get("start_cwd")
        if start_command:
            provider["start_command"] = start_command
        if start_cwd:
            provider["start_cwd"] = start_cwd

        if existing:
            idx = providers.index(existing)
            providers[idx] = provider
        else:
            providers.append(provider)
        _dump_user(data)
        return provider


def _base_models_of(pid: str) -> list[Any]:
    for p in _load_base_raw().get("providers") or []:
        if p.get("id") == pid:
            return [dict(m) for m in (p.get("models") or [])]
    return []


def delete_provider(provider_id: str) -> None:
    with _lock:
        data = _load_user_raw()
        providers = data.get("providers") or []
        # 若是默认层 provider → 标记 disabled；若是用户新增 → 直接移除
        base_ids = {p.get("id") for p in _load_base_raw().get("providers") or []}
        if provider_id in base_ids:
            # 用 disabled 标记隐藏
            for p in providers:
                if p.get("id") == provider_id:
                    p["disabled"] = True
                    break
            else:
                providers.append({"id": provider_id, "disabled": True})
        else:
            providers = [p for p in providers if p.get("id") != provider_id]
        data["providers"] = providers

        if data.get("default"):
            # 若默认模型属于被删 provider，清掉默认
            if data["default"].startswith(provider_id + "/"):
                data.pop("default", None)
        _dump_user(data)


def add_model(
    provider_id: str,
    *,
    model_id: str,
    model: str,
    label: str,
    context_window: int = 8192,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    thinking: bool = False,
    tools: bool = False,
    max_steps: int = 100,
    system_prompt: str | None = None,
    extra_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with _lock:
        data = _load_user_raw()
        provider = _find_or_clone_provider(data, provider_id)
        models = provider.setdefault("models", [])
        entry: dict[str, Any] = {
            "id": model_id,
            "model": model,
            "label": label,
            "context_window": context_window,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "thinking": thinking,
            "tools": tools,
            "max_steps": max_steps,
        }
        if system_prompt:
            entry["system_prompt"] = system_prompt
        if extra_body:
            entry["extra_body"] = extra_body

        for i, m in enumerate(models):
            if m.get("id") == model_id:
                models[i] = entry
                break
        else:
            models.append(entry)
        _dump_user(data)
        return entry


def _find_or_clone_provider(data: dict[str, Any], provider_id: str) -> dict[str, Any]:
    """在 user 层找 provider；找不到就从默认层克隆一份过来再改。"""
    providers = data.setdefault("providers", [])
    for p in providers:
        if p.get("id") == provider_id:
            return p
    # 从默认层克隆
    for bp in _load_base_raw().get("providers") or []:
        if bp.get("id") == provider_id:
            clone = dict(bp)
            clone["models"] = [dict(m) for m in (bp.get("models") or [])]
            providers.append(clone)
            return clone
    # 完全没有 → 建一个最小 provider
    newp: dict[str, Any] = {"id": provider_id, "models": []}
    providers.append(newp)
    return newp


def update_model(provider_id: str, model_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    with _lock:
        data = _load_user_raw()
        provider = _find_or_clone_provider(data, provider_id)
        for m in provider.get("models") or []:
            if m.get("id") == model_id:
                m.update(patch)
                _dump_user(data)
                return m
        return None


def delete_model(provider_id: str, model_id: str) -> None:
    with _lock:
        data = _load_user_raw()
        provider = _find_or_clone_provider(data, provider_id)
        provider["models"] = [m for m in (provider.get("models") or []) if m.get("id") != model_id]
        if data.get("default") == model_id:
            data.pop("default", None)
        _dump_user(data)


def set_default(model_id: str) -> None:
    with _lock:
        data = _load_user_raw()
        data["default"] = model_id
        _dump_user(data)


def get_default() -> str | None:
    user = _load_user_raw()
    if user.get("default"):
        return user["default"]
    return _load_base_raw().get("default")


def clear_default() -> None:
    with _lock:
        data = _load_user_raw()
        data.pop("default", None)
        _dump_user(data)


def reset_user() -> None:
    """一键还原：删掉用户覆盖层，回到默认模板。"""
    with _lock:
        if USER_CONFIG_PATH.is_file():
            USER_CONFIG_PATH.unlink()
