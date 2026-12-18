"""审批闸：会等、会拦、超时按拒绝、完全访问不打扰。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import approvals, changes as change_log, loop, tools
from app.core.config import ModelConfig
from app.core.events import Approval, End, TextDelta, ToolCall
from app.core.types import ChatMessage
from app.store.db import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    store = Store(tmp_path / "t.db")
    monkeypatch.setenv("HARNESS_WORKSPACE", str(ws))
    monkeypatch.setattr(change_log, "get_store", lambda: store)
    approvals._pending.clear()
    yield ws, store
    approvals._pending.clear()


def use_context(permission: str, events: list, interactive: bool = True) -> object:
    async def emit(ev) -> None:
        events.append(ev)

    return tools.set_context(
        session_id="s_a",
        run_id="r_a",
        permission=permission,
        changes=[],
        interactive=interactive,
        emit=emit,
    )


def test_workspace_permission_asks_then_writes(env):
    ws, store = env
    events: list = []
    token = use_context("workspace", events)
    try:
        async def main():
            task = asyncio.create_task(
                tools.call("write_file", json.dumps({"path": "ok.md", "content": "hi\n"}))
            )
            for _ in range(50):                      # 等审批请求出现
                if approvals.waiting():
                    break
                await asyncio.sleep(0.01)
            pend = approvals.waiting()[0]
            assert events and isinstance(events[0], Approval)
            assert events[0].path == "ok.md" and events[0].created is True
            approvals.resolve(pend["id"], True)
            return await task

        ok, out = asyncio.run(main())
    finally:
        tools.reset_context(token)

    assert ok and "新建" in out
    assert (ws / "ok.md").read_bytes() == b"hi\n"
    assert len(store.list_changes("s_a")) == 1


def test_denied_write_leaves_file_alone(env):
    ws, _ = env
    events: list = []
    token = use_context("workspace", events)
    try:
        async def main():
            task = asyncio.create_task(
                tools.call("write_file", json.dumps({"path": "no.md", "content": "x"}))
            )
            for _ in range(50):
                if approvals.waiting():
                    break
                await asyncio.sleep(0.01)
            approvals.resolve(approvals.waiting()[0]["id"], False)
            return await task

        ok, out = asyncio.run(main())
    finally:
        tools.reset_context(token)

    assert not ok and "没有批准" in out
    assert not (ws / "no.md").exists()


def test_timeout_counts_as_denied(env, monkeypatch):
    ws, _ = env
    monkeypatch.setattr(approvals, "TIMEOUT", 0.15)
    events: list = []
    token = use_context("workspace", events)
    try:
        ok, out = asyncio.run(
            tools.call("write_file", json.dumps({"path": "slow.md", "content": "x"}))
        )
    finally:
        tools.reset_context(token)

    assert not ok and "没人确认" in out
    assert not (ws / "slow.md").exists()
    assert approvals.waiting() == []


def test_full_permission_skips_gate(env):
    ws, _ = env
    events: list = []
    token = use_context("full", events)
    try:
        ok, out = asyncio.run(
            tools.call("write_file", json.dumps({"path": "auto.md", "content": "x\n"}))
        )
    finally:
        tools.reset_context(token)

    assert ok and (ws / "auto.md").exists()
    assert events == []                              # 完全访问不弹任何东西


def test_headless_run_does_not_block(env):
    """没有 SSE 连接（emit 为 None）时不该挂起——否则无头脚本会卡死。"""
    ws, _ = env
    token = tools.set_context(
        session_id="s_a", run_id="r_a", permission="workspace", changes=[], interactive=False
    )
    try:
        ok, _ = asyncio.run(tools.call("write_file", json.dumps({"path": "bg.md", "content": "x"})))
    finally:
        tools.reset_context(token)
    assert ok and (ws / "bg.md").exists()


def test_loop_surfaces_approval_event_and_continues(env, monkeypatch):
    """端到端（假 Provider）：审批事件要能被泵旁路推出去，批准后流程继续。"""
    ws, _ = env
    script = [
        [
            ToolCall(id="c1", name="write_file", args='{"path": "chat.md", "content": "v1\\n"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("写完了"), End(reason="stop")],
    ]

    class FakeProvider:
        def __init__(self):
            self.n = 0

        async def chat_stream(self, messages, opts):  # noqa: ANN001
            step = script[min(self.n, len(script) - 1)]
            self.n += 1
            for ev in step:
                yield ev

    monkeypatch.setattr(loop, "get_provider", lambda cfg: FakeProvider())

    cfg = ModelConfig(
        id="t/m", model="m", label="t", provider_id="t", provider_label="t",
        kind="openai-compat", base_url="http://127.0.0.1:9/v1",
        context_window=8192, max_tokens=256, tools=True, max_steps=3,
    )

    async def main():
        events: list = []

        async def emit(ev) -> None:
            events.append(ev)
            if isinstance(ev, Approval):
                approvals.resolve(ev.id, True)

        out = [
            ev
            async for ev in loop.run_turn(
                cfg, [ChatMessage(role="user", content="写 chat.md")],
                session_id="s_a", run_id="r_a", permission="workspace", emit=emit,
            )
        ]
        return out, events

    out, side = asyncio.run(main())
    assert any(isinstance(e, Approval) for e in side)
    assert any(e.TYPE == "change" for e in out)
    assert (ws / "chat.md").read_bytes() == b"v1\n"
    assert out[-1].reason == "stop"
