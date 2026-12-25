"""命令白名单：前缀/正则命中、控制符拦截、命中即免审批、未命中仍走审批。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import allowlist, approvals, tools


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / ".harness").mkdir(parents=True)
    monkeypatch.setenv("HARNESS_WORKSPACE", str(root))
    approvals._pending.clear()
    yield root
    approvals._pending.clear()


def write_allow(ws, payload) -> None:
    (ws / allowlist.CONFIG_REL).write_text(json.dumps(payload), encoding="utf-8")


def run_shell(command: str, events: list | None = None) -> tuple[bool, str]:
    events = events if events is not None else []

    async def emit(ev) -> None:
        events.append(ev)

    token = tools.set_context(
        session_id="s_test", run_id="r_test", permission="workspace",
        changes=[], interactive=True, emit=emit,
    )
    try:
        return asyncio.run(tools.call("run_shell", json.dumps({"command": command})))
    finally:
        tools.reset_context(token)


def test_prefix_and_regex_entries(ws):
    write_allow(ws, ["python -m pytest", "/^pnpm (run )?\\w+$/"])
    assert allowlist.matches("python -m pytest -q -x")
    assert allowlist.matches("python -m pytest")
    assert allowlist.matches("pnpm build")
    # 前缀必须落在词边界上：pytest-x 不是 pytest 的参数
    assert not allowlist.matches("python -m pytestcache")
    assert not allowlist.matches("pnpm build --watch extra")


def test_control_characters_never_pass(ws):
    write_allow(ws, ["python -m pytest"])
    for cmd in (
        "python -m pytest && rm -rf /",
        "python -m pytest; rm -rf /",
        "python -m pytest | tee out.txt",
        "python -m pytest > out.txt",
        "python -m pytest $(whoami)",
        "python -m pytest\nrm -rf /",
    ):
        assert not allowlist.matches(cmd), cmd


def test_no_config_or_bad_config_means_always_approval(ws):
    assert not allowlist.matches("echo hi")
    (ws / allowlist.CONFIG_REL).write_text("{ 不是 json", encoding="utf-8")
    assert not allowlist.matches("echo hi")


def test_allowlisted_shell_skips_approval(ws):
    write_allow(ws, ["echo"])
    events: list = []
    ok, out = run_shell("echo hi", events)
    assert ok and "hi" in out
    assert not events                 # 没有 approval 事件
    assert not approvals._pending     # 也没有挂起的审批


def test_unlisted_shell_still_asks(ws, monkeypatch):
    write_allow(ws, ["echo"])
    asked: list = []

    async def fake_wait(pending, timeout=None):
        asked.append(pending.summary)
        return False, "已拒绝"

    monkeypatch.setattr(approvals, "wait", fake_wait)
    events: list = []
    ok, out = run_shell("curl http://example.com", events)
    assert not ok and "没有批准" in out
    assert asked and "curl" in asked[0]
    assert events and events[0].TYPE == "approval"


def test_tool_allowlist_exact_and_regex(ws):
    write_allow(ws, {"commands": ["python -m pytest"], "tools": ["mcp__demo__echo", "/^mcp__demo__.*$/"]})
    assert allowlist.matches("python -m pytest -q")
    assert allowlist.tool_allowed("mcp__demo__echo")
    assert allowlist.tool_allowed("mcp__demo__other")
    # 不支持前缀：没被正则覆盖的同名 server 工具仍然要审批
    assert not allowlist.tool_allowed("mcp__other__echo")
    assert not allowlist.tool_allowed("")


def test_allowlisted_mcp_tool_skips_approval(ws):
    write_allow(ws, {"tools": ["mcp__demo__echo"]})
    name = "mcp__demo__echo"

    async def handler(args):
        return "echo ok"

    tools.tool(name, "假的 MCP 工具", {"type": "object", "properties": {}})(handler)
    events: list = []

    async def emit(ev) -> None:
        events.append(ev)

    token = tools.set_context(
        session_id="s_a", run_id="r_a", permission="workspace",
        changes=[], plan=[], interactive=True, emit=emit,
    )
    try:
        ok, out = asyncio.run(tools.call(name, "{}"))
    finally:
        tools.reset_context(token)
        tools._REGISTRY.pop(name, None)
    assert ok and "echo ok" in out
    assert not events and not approvals._pending
