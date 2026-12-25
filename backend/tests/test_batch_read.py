"""批量读取：一次调用读多个文件，单个失败不影响其它文件。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import tools


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.md").write_text("# A\n正文\n", encoding="utf-8")
    (root / "b.md").write_text("# B\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_WORKSPACE", str(root))
    return root


def call(args: dict) -> tuple[bool, str]:
    return asyncio.run(tools.call("read_file", json.dumps(args, ensure_ascii=False)))


def test_reads_multiple_files_in_one_call(ws):
    ok, out = call({"paths": ["a.md", "b.md"]})
    assert ok
    assert "a.md（3 行）" in out and "# A" in out
    assert "b.md（2 行）" in out and "# B" in out


def test_missing_file_does_not_kill_the_batch(ws):
    ok, out = call({"paths": ["a.md", "nope.md"]})
    assert ok
    assert "# A" in out and "读取失败" in out and "nope.md" in out


def test_rejects_empty_and_oversized_batches(ws):
    ok, out = call({"paths": []})
    assert not ok and "path" in out
    ok, out = call({"paths": [f"f{i}.md" for i in range(tools.BATCH_READ_MAX + 1)]})
    assert not ok and "分批" in out
    ok, out = call({})
    assert not ok and "paths" in out


def test_single_path_still_works(ws):
    ok, out = call({"path": "a.md"})
    assert ok and out.startswith("a.md（3 行）")


def test_batch_caps_each_file_so_later_ones_survive(ws):
    (ws / "big.md").write_text("行\n" * 2000, encoding="utf-8")
    ok, out = call({"paths": ["big.md", "a.md"]})
    assert ok
    assert "按批读上限截断" in out
    assert "a.md（3 行）" in out          # 第二个文件没有被整体截掉
