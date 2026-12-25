"""文件管理接口的边界测试：能列、能读、能拒。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_info_points_at_repo_root(client):
    body = client.get("/api/fs/info").json()
    assert body["exists"] is True
    assert Path(body["root"]).name == "Prosperity"
    assert ".venv" in body["deny_dirs"]


def test_switch_workspace_changes_root_and_keeps_recent(client, tmp_path):
    """切换工作区：root 跟着变、工具与文件树立刻生效，最近列表记住来过的目录。"""
    target = tmp_path / "another-repo"
    target.mkdir()
    (target / "hello.py").write_text("print(1)\n", encoding="utf-8")
    original = client.get("/api/fs/info").json()["root"]

    body = client.post("/api/fs/workspace", json={"path": str(target)}).json()
    assert Path(body["root"]) == target.resolve()
    assert str(target.resolve()) in body["recent"]
    # 文件树读到的是新工作区的文件
    names = [e["name"] for e in client.get("/api/fs/tree").json()["entries"]]
    assert "hello.py" in names

    # 切回去，避免影响同模块其他用例
    client.post("/api/fs/workspace", json={"path": original})
    assert Path(client.get("/api/fs/info").json()["root"]) == Path(original)


def test_switch_workspace_rejects_missing_dir(client):
    bad = client.post("/api/fs/workspace", json={"path": "Z:/definitely/not/here"})
    assert bad.status_code == 400
    assert "不存在" in bad.json()["detail"]
    assert client.post("/api/fs/workspace", json={}).status_code == 400


def test_tree_lists_root_and_hides_deny(client):
    body = client.get("/api/fs/tree").json()
    names = [e["name"] for e in body["entries"]]
    assert "backend" in names and "README.md" in names
    # 黑名单与点文件默认都不出现
    assert not {".git", ".venv", "node_modules"} & set(names)
    # 目录排在文件前面
    kinds = [e["kind"] for e in body["entries"]]
    assert kinds == sorted(kinds, key=lambda k: 0 if k == "dir" else 1)


def test_tree_blocks_deny_and_escape(client):
    assert client.get("/api/fs/tree?path=.venv").status_code == 400
    assert client.get("/api/fs/tree?path=../../").status_code == 400
    assert client.get("/api/fs/tree?path=no_such_dir").status_code == 404
    assert client.get("/api/fs/tree?path=README.md").status_code == 400


def test_file_text_ok(client):
    body = client.get("/api/fs/file?path=models.yaml").json()
    assert body["kind"] == "text"
    assert body["language"] == "yaml"
    assert "default:" in body["content"]
    assert body["truncated"] is False
    assert body["lines"] >= 1


def test_file_blocks_secret_and_escape(client):
    assert client.get("/api/fs/file?path=.env").status_code == 400
    assert client.get("/api/fs/file?path=../../Windows/win.ini").status_code == 400
    assert client.get("/api/fs/file?path=.venv/pyvenv.cfg").status_code == 400
    assert client.get("/api/fs/file?path=nope.txt").status_code == 404


def test_image_is_metadata_only(client):
    body = client.get("/api/fs/file?path=frontend/public/brand.png").json()
    assert body["kind"] == "image"
    assert "content" not in body
    assert body["size"] > 0


def test_raw_streams_bytes(client):
    res = client.get("/api/fs/raw?path=frontend/public/brand.png")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/png"
    assert res.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_search_matches_name(client):
    body = client.get("/api/fs/search?q=brand").json()
    assert any(r["path"].endswith("brand.png") for r in body["results"])
    # 太短的查询直接返回空，避免把整棵树吐出来
    assert client.get("/api/fs/search?q=b").json()["results"] == []


def test_workspace_env_override(client, tmp_path, monkeypatch):
    (tmp_path / "hello.md").write_bytes(b"# hi\n")  # 二进制写，避开 Windows 的 CRLF 转换
    (tmp_path / "sub").mkdir()
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))

    assert Path(client.get("/api/fs/info").json()["root"]) == tmp_path.resolve()
    names = [e["name"] for e in client.get("/api/fs/tree").json()["entries"]]
    assert names == ["sub", "hello.md"]
    assert client.get("/api/fs/file?path=hello.md").json()["content"] == "# hi\n"
