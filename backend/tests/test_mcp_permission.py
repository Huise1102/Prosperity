"""MCP 工具的权限：只读档不暴露也不执行，工作区内修改档每次调用都走审批。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import approvals, tools

NAME = "mcp__demo__echo"


@pytest.fixture
def mcp_tool():
    async def handler(args):
        return f"echo: {args.get('text', '')}"

    tools.tool(
        NAME,
        "假的 MCP 工具",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    )(handler)
    approvals._pending.clear()
    try:
        yield NAME
    finally:
        tools._REGISTRY.pop(NAME, None)
        approvals._pending.clear()


def call(permission: str, events: list, interactive: bool = True) -> tuple[bool, str]:
    async def emit(ev) -> None:
        events.append(ev)

    token = tools.set_context(
        session_id="s_m", run_id="r_m", permission=permission,
        changes=[], interactive=interactive, emit=emit,
    )
    try:
        return asyncio.run(tools.call(NAME, json.dumps({"text": "hi"})))
    finally:
        tools.reset_context(token)


def test_readonly_hides_and_blocks(mcp_tool):
    readonly = [t["function"]["name"] for t in tools.schemas("readonly")]
    assert NAME not in readonly
    assert NAME in [t["function"]["name"] for t in tools.schemas("workspace")]

    ok, out = call("readonly", [])
    assert not ok and "只读" in out


def test_workspace_asks_approval(mcp_tool, monkeypatch):
    asked: list = []

    async def deny(pending, timeout=None):
        asked.append(pending.tool)
        return False, "已拒绝"

    monkeypatch.setattr(approvals, "wait", deny)
    events: list = []
    ok, out = call("workspace", events)
    assert not ok and "没有批准" in out
    assert asked == [NAME]
    # 审批卡片要把参数亮出来，否则用户不知道这次要执行什么
    assert events and events[0].TYPE == "approval" and events[0].tool == NAME
    assert "hi" in events[0].diff


def test_workspace_approved_runs_tool(mcp_tool, monkeypatch):
    async def allow(pending, timeout=None):
        return True, "已批准"

    monkeypatch.setattr(approvals, "wait", allow)
    ok, out = call("workspace", [])
    assert ok and "echo: hi" in out


def test_full_permission_skips_approval(mcp_tool):
    events: list = []
    ok, out = call("full", events)
    assert ok and "echo: hi" in out
    assert not events
