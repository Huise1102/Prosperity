"""偏好：默认模板、AGENTS.md 发现、保存、长度闸与注入块。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent import preferences
from app.main import app


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "DATA_DIR", tmp_path)
    monkeypatch.setattr(preferences, "PATH", tmp_path / "harness.md")
    # 工作区根指向临时目录，避免读到真实仓库里的 AGENTS.md
    monkeypatch.setattr(preferences.workspace, "root", lambda: tmp_path)
    return tmp_path


def test_defaults_when_files_missing(data_dir):
    view = preferences.load()
    assert view["is_default"] is True
    assert view["body"] == preferences.DEFAULT_HARNESS
    assert view["max_chars"] == preferences.MAX_CHARS
    assert view["agents"]["exists"] is False
    # 模板不进上下文：两份文件都不存在时注入块为空
    assert preferences.build() == ("", [])


def test_project_rules_only(data_dir):
    (data_dir / "AGENTS.md").write_text("只改被点名的文件", encoding="utf-8")
    block, sources = preferences.build()
    assert "【项目规则（AGENTS.md）】" in block
    assert "只改被点名的文件" in block
    assert sources == [{"path": "AGENTS.md", "chars": len("只改被点名的文件"), "kind": "project"}]

    view = preferences.load()
    assert view["agents"]["exists"] is True
    assert view["agents"]["chars"] == len("只改被点名的文件")


def test_project_rules_come_before_personal_prefs(data_dir):
    (data_dir / "AGENTS.md").write_text("项目规则", encoding="utf-8")
    preferences.save("个人偏好")

    block, sources = preferences.build()
    assert block.index("【项目规则（AGENTS.md）】") < block.index("【用户偏好（harness.md）】")
    assert [s["kind"] for s in sources] == ["project", "personal"]
    assert [s["chars"] for s in sources] == [len("项目规则"), len("个人偏好")]


def test_save_and_build_block(data_dir):
    preferences.save("回答简洁，不要 emoji")
    assert (data_dir / "harness.md").read_text(encoding="utf-8") == "回答简洁，不要 emoji"

    block, sources = preferences.build()
    assert "【用户偏好（harness.md）】" in block
    assert "不要 emoji" in block
    assert sources[0]["kind"] == "personal"

    view = preferences.load()
    assert view["is_default"] is False
    assert view["chars"] == len("回答简洁，不要 emoji")


def test_empty_file_is_not_injected(data_dir):
    preferences.save("   ")
    assert preferences.build() == ("", [])


def test_save_rejects_too_long(data_dir):
    with pytest.raises(ValueError):
        preferences.save("x" * (preferences.MAX_CHARS + 1))
    assert not (data_dir / "harness.md").exists()


def test_api_roundtrip(data_dir):
    with TestClient(app) as client:
        listed = client.get("/api/preferences").json()
        assert listed["max_chars"] == preferences.MAX_CHARS
        assert listed["is_default"] is True
        assert listed["agents"]["exists"] is False

        put = client.put("/api/preferences", json={"body": "先给结论"})
        assert put.status_code == 200
        assert put.json()["body"] == "先给结论"
        assert put.json()["is_default"] is False

        bad = client.put(
            "/api/preferences", json={"body": "y" * (preferences.MAX_CHARS + 1)}
        )
        assert bad.status_code == 400
