"""诊断回灌：命令来源、when 过滤、失败摘要、超时、命令缺失的边界。"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from app.agent import checks


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "backend").mkdir(parents=True)
    (root / "frontend").mkdir()
    (root / ".harness").mkdir()
    monkeypatch.setenv("HARNESS_WORKSPACE", str(root))
    monkeypatch.delenv(checks.ENV_KEY, raising=False)
    return root


def write_cfg(ws, payload) -> None:
    (ws / checks.CONFIG_REL).write_text(json.dumps(payload), encoding="utf-8")


def cfg_two_checks() -> list[dict]:
    return [
        {"name": "后端测试", "cmd": "pytest -q", "cwd": "backend", "when": ["backend/**/*.py"]},
        {"name": "前端类型", "cmd": "tsc --noEmit", "cwd": "frontend",
         "when": ["frontend/**/*.ts", "frontend/**/*.tsx"]},
    ]


def py(code: str) -> str:
    """构造一条用当前解释器执行的命令，避免依赖 PATH 里的 python。"""
    return f'"{sys.executable}" -c "{code}"'


def test_discover_reads_config_and_filters_by_changed(ws):
    write_cfg(ws, cfg_two_checks())

    back = checks.discover(["backend/app/main.py"])
    assert [c.name for c in back] == ["后端测试"]
    assert back[0].cwd == "backend" and back[0].source == checks.CONFIG_REL

    front = checks.discover(["frontend/src/App.tsx"])
    assert [c.name for c in front] == ["前端类型"]

    # `backend/**/*.py` 也要能匹配直接子文件（fnmatch 的 `**/` 默认要求至少一层目录）
    assert [c.name for c in checks.discover(["backend/demo.py"])] == ["后端测试"]

    # 改的是文档 → 一条都不用跑；没有改动 → 带 when 的条目也不跑
    assert checks.discover(["README.md"]) == []
    assert checks.discover() == []


def test_discover_skips_escaping_or_blocked_cwd(ws):
    write_cfg(ws, [
        {"cmd": "echo 1", "cwd": "../outside"},
        {"cmd": "echo 2", "cwd": ".git"},
        {"cmd": "echo 3", "cwd": "no/such/dir"},
        {"cmd": "echo 4"},
    ])
    found = checks.discover(["a.py"])
    assert [c.cmd for c in found] == ["echo 4"]


def test_env_fallback_used_when_no_config(ws, monkeypatch):
    monkeypatch.setenv(checks.ENV_KEY, "echo a; echo b")
    found = checks.discover(["a.py"])
    assert [c.cmd for c in found] == ["echo a", "echo b"]
    assert all(c.cwd == "." for c in found)
    assert found[0].source.startswith("env:")


def test_run_reports_failure_digest(ws):
    item = checks.Check(cmd=py("print('FAILED tests/test_a.py::test_b'); raise SystemExit(1)"))
    ok, digest, runs = asyncio.run(checks.run([item]))
    assert not ok
    assert "未通过" in digest and "FAILED tests/test_a.py::test_b" in digest
    assert runs[0]["ok"] is False and runs[0]["exit"] == 1


def test_run_stops_after_first_failure(ws):
    first = checks.Check(cmd=py("raise SystemExit(2)"), name="first")
    second = checks.Check(cmd="echo done > marker.txt", name="second")
    ok, _, runs = asyncio.run(checks.run([first, second]))
    assert not ok
    assert [r["name"] for r in runs] == ["first"]
    assert not (ws / "marker.txt").exists()


def test_run_timeout_is_not_a_pass(ws):
    item = checks.Check(cmd=py("import time; time.sleep(5)"))
    ok, digest, runs = asyncio.run(checks.run([item], timeout=0.3))
    assert not ok
    assert runs[0]["timed_out"] is True
    assert "仍未结束" in digest


def test_missing_command_counts_as_skipped(ws):
    item = checks.Check(cmd="harness-no-such-command-xyz")
    ok, _, runs = asyncio.run(checks.run([item], timeout=20))
    assert ok
    assert runs[0]["skipped"] == "命令不可用"


def test_digest_keeps_error_lines_only():
    text = "collected 3 items\nFAILED tests/test_a.py::test_b\n1 failed, 2 passed"
    digest = checks._digest(text)
    assert "FAILED" in digest
    assert "collected" not in digest
    # 没有错误行时退化成末尾几行，而不是返回空
    assert checks._digest("a\nb\nc").endswith("c")
