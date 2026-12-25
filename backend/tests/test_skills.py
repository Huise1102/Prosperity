"""技能库：frontmatter 解析、清单接口与注入闸。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent import skills
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_builtin_skills_are_listed():
    ids = [s["id"] for s in skills.list_skills()]
    assert "code-review" in ids
    assert "doc-writing" in ids


def test_frontmatter_is_parsed():
    skill = skills.get_skill("code-review")
    assert skill is not None
    assert skill["name"] == "代码审查"
    assert skill["description"]
    assert "审查" in skill["body"]
    assert "---" not in skill["body"]


def test_bad_ids_are_rejected():
    assert skills.get_skill("no_such_skill") is None
    assert skills.get_skill("../README") is None
    assert skills.get_skill("") is None


def test_build_block_is_bounded():
    assert skills.build_block([]) == ""
    block = skills.build_block(["code-review", "doc-writing", "code-review"])
    assert "### 代码审查" in block
    assert "### 文档写作" in block
    # 重复 id 只注入一次
    assert block.count("### 代码审查") == 1
    assert len(block) <= skills.MAX_CHARS + 200


def test_build_block_ignores_unknown_and_caps_count():
    block = skills.build_block(["no_such_skill"])
    assert block == ""
    many = ["code-review"] * 20
    assert skills.build_block(many).count("### ") == 1


def test_menu_only_lists_ids_and_descriptions():
    text = skills.menu(["code-review", "doc-writing"])
    assert "- code-review：" in text
    assert "load_skill" in text
    # 菜单不下发正文：正文的二级标题不该出现，长度也远小于整份注入
    assert "### " not in text
    assert len(text) < len(skills.build_block(["code-review", "doc-writing"]))
    assert skills.menu([]) == ""
    assert skills.menu(["no_such_skill"]) == ""


def test_api_lists_skills(client):
    body = client.get("/api/skills").json()
    items = body["skills"]
    assert any(s["id"] == "code-review" for s in items)
    assert all({"id", "name", "description", "body", "chars"} <= set(s) for s in items)
    assert body["max_chars"] == skills.MAX_CHARS


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    path = tmp_path / "user-skills"
    monkeypatch.setattr(skills, "USER_DIR", path)
    return path


def test_save_and_delete_user_skill(user_dir):
    item = skills.save("my-skill", "我的技能", "一句描述", "做某件事的步骤")
    assert (user_dir / "my-skill.md").is_file()
    assert item["name"] == "我的技能"
    assert skills.get_skill("my-skill")["source"] == "user"

    assert skills.delete("my-skill") is True
    assert not (user_dir / "my-skill.md").exists()
    assert skills.delete("my-skill") is False


def test_save_auto_id_and_validation(user_dir):
    item = skills.save(None, "自动编号", "", "内容")
    assert item["id"].startswith("skill-")
    with pytest.raises(ValueError):
        skills.save("../evil", "x", "", "内容")
    with pytest.raises(ValueError):
        skills.save("empty", "x", "", "")


def test_delete_builtin_is_refused(user_dir):
    assert skills.delete("code-review") is False


def test_api_create_and_delete(client, user_dir):
    created = client.post(
        "/api/skills",
        json={"id": "gui-skill", "name": "界面技能", "description": "从设置页创建", "body": "按步骤执行"},
    )
    assert created.status_code == 200
    assert created.json()["skill"]["source"] == "user"

    listed = client.get("/api/skills").json()["skills"]
    assert any(s["id"] == "gui-skill" for s in listed)

    assert client.delete("/api/skills/gui-skill").status_code == 200
    assert client.delete("/api/skills/gui-skill").status_code == 404
    assert client.delete("/api/skills/code-review").status_code == 404

