"""模型配置 CRUD 测试：验证 user 覆盖层合并 + 增删改 + 默认切换 + 一键还原。"""

from __future__ import annotations

import pytest

from app.core import userconfig
from app.core.config import load_settings, reload_settings


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path, monkeypatch):
    monkeypatch.setattr(userconfig, "USER_CONFIG_PATH", tmp_path / "models.user.yaml")
    # 清掉 load_settings 的 lru 缓存，让每次读都走最新合并
    load_settings.cache_clear()
    yield
    load_settings.cache_clear()


def test_default_has_three_buckets():
    s = load_settings()
    # 默认模板里 local/cloud/api 三个 provider 都在
    assert s.default_model_id == "cloud/qwen3-30b-a3b"
    assert "local/deepseek-r1-7b" in s.models
    assert "api/deepseek-chat" in s.models


def test_add_model_to_provider():
    userconfig.add_model(
        "api",
        model_id="api/gpt-4o-mini",
        model="gpt-4o-mini",
        label="GPT-4o mini",
        context_window=128000,
        tools=True,
    )
    s = reload_settings()
    assert "api/gpt-4o-mini" in s.models
    m = s.models["api/gpt-4o-mini"]
    assert m.model == "gpt-4o-mini"
    assert m.tools is True
    assert m.context_window == 128000


def test_upsert_new_provider():
    userconfig.upsert_provider(
        provider_id="openai",
        label="OpenAI 官方",
        kind="openai-compat",
        base_url="https://api.openai.com/v1",
        api_key="sk-test1234567890",
    )
    userconfig.add_model(
        "openai",
        model_id="openai/gpt-4o",
        model="gpt-4o",
        label="GPT-4o",
    )
    s = reload_settings()
    assert "openai/gpt-4o" in s.models
    cfg = s.models["openai/gpt-4o"]
    assert cfg.base_url == "https://api.openai.com/v1"
    assert cfg.api_key == "sk-test1234567890"
    assert cfg.provider_label == "OpenAI 官方"


def test_set_default_and_persist():
    userconfig.set_default("api/deepseek-chat")
    s = reload_settings()
    assert s.default_model_id == "api/deepseek-chat"
    # 重新读文件确认落盘
    assert userconfig.get_default() == "api/deepseek-chat"


def test_delete_model_and_default_clear():
    userconfig.set_default("api/deepseek-chat")
    userconfig.delete_model("api", "api/deepseek-chat")
    s = reload_settings()
    assert "api/deepseek-chat" not in s.models
    # 默认被删 → 回退到模板默认
    assert s.default_model_id == "cloud/qwen3-30b-a3b"


def test_delete_provider_marks_disabled():
    userconfig.delete_provider("local")
    s = reload_settings()
    # local provider 被 disabled，其模型不再出现
    assert "local/deepseek-r1-7b" not in s.models


def test_reset_clears_user_layer():
    userconfig.set_default("api/deepseek-chat")
    userconfig.add_model("api", model_id="api/xxx", model="xxx", label="xxx")
    userconfig.reset_user()
    s = reload_settings()
    assert "api/xxx" not in s.models
    assert s.default_model_id == "cloud/qwen3-30b-a3b"


def test_update_model_fields():
    # 先加一个模型，再编辑它的多个字段
    userconfig.add_model(
        "api",
        model_id="api/editable",
        model="old-model",
        label="旧名字",
        context_window=8192,
        temperature=0.7,
        max_tokens=1024,
        tools=False,
        thinking=False,
    )
    result = userconfig.update_model(
        "api",
        "api/editable",
        {
            "model": "new-model",
            "label": "新名字",
            "context_window": 32768,
            "tools": True,
            "thinking": True,
        },
    )
    assert result is not None
    s = reload_settings()
    m = s.models["api/editable"]
    assert m.model == "new-model"
    assert m.label == "新名字"
    assert m.context_window == 32768
    assert m.tools is True
    assert m.thinking is True
    # 未改的字段保持不变
    assert m.temperature == 0.7
    assert m.max_tokens == 1024


def test_update_model_nonexistent_returns_none():
    assert userconfig.update_model("api", "api/nope", {"label": "x"}) is None
