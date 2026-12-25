"""@ 引用的边界：能注入、不越界、不炸上下文。"""

from __future__ import annotations

from app.agent import mentions


def test_injects_markdown_with_fence(monkeypatch, tmp_path):
    """用临时工作区里的文件断言注入格式：真实 README 会长大，不能拿它当固定夹具。"""
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))
    (tmp_path / "README.md").write_bytes("# 说明\n\n正文\n".encode())
    block, used = mentions.build("看一下 @README.md 讲了什么")
    assert used == ["README.md"]
    assert block.startswith("用户用 @ 引用")
    assert "### README.md" in block
    assert "```markdown" in block


def test_skips_secret_and_escape():
    block, used = mentions.build("@.env @.venv/pyvenv.cfg @../../Windows/win.ini")
    assert used == []
    assert block == ""


def test_skips_missing_and_plain_at():
    assert mentions.build("@nobody.md 在吗")[1] == []
    assert mentions.build("发给 @张三 的邮件")[1] == []


def test_dedupes_and_drops_trailing_punctuation():
    _, used = mentions.build("@models.yaml，再看 @models.yaml")
    assert used == ["models.yaml"]


def test_caps_file_count(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))
    for i in range(8):
        (tmp_path / f"f{i}.md").write_bytes(b"hi\n")
    block, used = mentions.build(" ".join(f"@f{i}.md" for i in range(8)))
    assert len(used) == mentions.MAX_FILES
    assert len(block) < mentions.MAX_TOTAL


def test_big_file_is_not_injected(monkeypatch, tmp_path):
    """超过单文件上限的大文件只给提示，不注入正文，避免一条消息吃满上下文。"""
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))
    (tmp_path / "big.txt").write_bytes(b"x" * (mentions.MAX_PER_FILE + 5000))
    block, used = mentions.build("@big.txt")
    assert used == ["big.txt"]
    assert "未注入正文" in block
    assert "x" * 100 not in block
    assert len(block) < 1000


def test_big_file_points_to_read_file(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))
    (tmp_path / "big.txt").write_bytes(b"x" * (mentions.MAX_PER_FILE + 5000))
    block, _ = mentions.build("@big.txt")
    assert "read_file" in block and "offset/limit" in block


def test_resolves_trailing_chinese_without_space(monkeypatch, tmp_path):
    """`@a.md看一下` 这种没空格写法也要能定位到 a.md，而不是静默丢弃。"""
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))
    (tmp_path / "plan.md").write_bytes(b"# hi\n")
    block, used = mentions.build("@plan.md看一下这个")
    assert used == ["plan.md"]
    assert "# hi" in block



