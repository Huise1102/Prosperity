"""写工具与改动记录：能改、改得准、只读挡得住、diff 算得对。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent import changes as change_log
from app.agent import loop, tools
from app.core.events import Change, End, TextDelta, ToolCall
from app.core.types import ChatMessage
from app.store.db import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    """临时工作区 + 临时库，并把工具的记录通道指过去。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_bytes(b"line1\nline2\nline3\n")
    store = Store(tmp_path / "t.db")
    monkeypatch.setenv("HARNESS_WORKSPACE", str(ws))
    monkeypatch.setattr(change_log, "get_store", lambda: store)

    token = tools.set_context(
        session_id="s_test", run_id="r_test", permission="workspace", changes=[]
    )
    yield ws, store
    tools.reset_context(token)


def run(name: str, args: dict) -> tuple[bool, str]:
    return asyncio.run(tools.call(name, json.dumps(args)))


def test_write_file_creates_and_records(env):
    ws, store = env
    tools.set_call("call_1")
    ok, out = run("write_file", {"path": "sub/note.md", "content": "a\nb\n"})
    assert ok and "新建" in out and "+2" in out
    assert (ws / "sub" / "note.md").read_bytes() == b"a\nb\n"

    rows = store.list_changes("s_test")
    assert len(rows) == 1
    row = rows[0]
    assert row["path"] == "sub/note.md"
    assert row["created_new"] == 1 and row["added"] == 2 and row["removed"] == 0
    assert row["call_id"] == "call_1"


def test_write_file_no_change_fails_loudly(env):
    """内容一致必须报失败：否则模型会把「没改」说成「已改」。"""
    ws, store = env
    ok, out = run("write_file", {"path": "a.txt", "content": "line1\nline2\nline3\n"})
    assert not ok and "未写入" in out
    assert store.list_changes("s_test") == []


def test_edit_file_replaces_once(env):
    ws, store = env
    ok, out = run("edit_file", {"path": "a.txt", "old": "line2", "new": "LINE2!"})
    assert ok and "+1" in out and "−1" in out
    assert (ws / "a.txt").read_bytes() == b"line1\nLINE2!\nline3\n"

    detail = store.get_change(store.list_changes("s_test")[0]["id"])
    diff = change_log.unified(detail["before"], detail["after"], detail["path"])
    assert "-line2" in diff and "+LINE2!" in diff


def test_edit_file_requires_unique_match(env):
    ws, _ = env
    (ws / "dup.txt").write_bytes(b"same\nsame\n")
    ok, out = run("edit_file", {"path": "dup.txt", "old": "same", "new": "x"})
    assert not ok and "2 次" in out

    ok, out = run("edit_file", {"path": "dup.txt", "old": "nope", "new": "x"})
    assert not ok and "找不到" in out

    # 报错时文件不能被写坏
    assert (ws / "dup.txt").read_bytes() == b"same\nsame\n"


def test_readonly_blocks_write(env):
    ws, store = env
    token = tools.set_context(
        session_id="s_test", run_id="r_test", permission="readonly", changes=[]
    )
    try:
        ok, out = run("write_file", {"path": "a.txt", "content": "x"})
        assert not ok and "只读" in out
        assert (ws / "a.txt").read_bytes() == b"line1\nline2\nline3\n"
        assert store.list_changes("s_test") == []
    finally:
        tools.reset_context(token)

    names = [t["function"]["name"] for t in tools.schemas("readonly")]
    assert "write_file" not in names and "edit_file" not in names
    assert "read_file" in names


def test_write_blocks_secret_and_escape(env):
    assert not run("write_file", {"path": ".env", "content": "KEY=1"})[0]
    assert not run("write_file", {"path": "../outside.txt", "content": "x"})[0]
    assert not run("edit_file", {"path": "../../etc/passwd", "old": "a", "new": "b"})[0]


def test_loop_emits_change_event(env, monkeypatch):
    ws, _ = env
    script = [
        [
            ToolCall(id="c1", name="write_file", args='{"path": "note.md", "content": "hi\\n"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("写好了"), End(reason="stop")],
    ]

    class FakeProvider:
        def __init__(self):
            self.calls = 0

        async def chat_stream(self, messages, opts):  # noqa: ANN001
            step = script[min(self.calls, len(script) - 1)]
            self.calls += 1
            for ev in step:
                yield ev

    monkeypatch.setattr(loop, "get_provider", lambda cfg: FakeProvider())

    from app.core.config import ModelConfig

    cfg = ModelConfig(
        id="test/model", model="m", label="测试", provider_id="t", provider_label="t",
        kind="openai-compat", base_url="http://127.0.0.1:9/v1",
        context_window=8192, max_tokens=256, tools=True, max_steps=3,
    )

    async def collect():
        return [
            ev
            async for ev in loop.run_turn(
                cfg, [ChatMessage(role="user", content="写个 note.md")],
                session_id="s_test", run_id="r_test", permission="workspace",
            )
        ]

    events = asyncio.run(collect())
    changed = [ev for ev in events if isinstance(ev, Change)]
    assert len(changed) == 1
    assert changed[0].path == "note.md"
    assert changed[0].call_id == "c1"
    assert changed[0].created is True
    assert (ws / "note.md").read_bytes() == b"hi\n"


def test_changes_api(env, monkeypatch, tmp_path):
    _, store = env
    run("edit_file", {"path": "a.txt", "old": "line2", "new": "LINE2"})

    from fastapi.testclient import TestClient

    from app.api import changes as changes_api
    from app.main import app

    monkeypatch.setattr(changes_api, "get_store", lambda: store)

    with TestClient(app) as client:
        listed = client.get("/api/changes?session_id=s_test").json()["changes"]
        assert len(listed) == 1 and listed[0]["path"] == "a.txt"

        detail = client.get(f"/api/changes/{listed[0]['id']}").json()
        assert "+LINE2" in detail["diff"] and "-line2" in detail["diff"]
        assert detail["truncated"] is False

        assert client.get("/api/changes/c_nope").status_code == 404


@pytest.fixture
def api(env, monkeypatch):
    """带临时库的 TestClient：routes 里的 get_store 指向 env 的库。"""
    from fastapi.testclient import TestClient

    from app.api import changes as changes_api
    from app.main import app

    ws, store = env
    monkeypatch.setattr(changes_api, "get_store", lambda: store)
    with TestClient(app) as client:
        yield client, ws, store


def test_revert_created_file_deletes_it(api):
    client, ws, store = api
    assert run("write_file", {"path": "made.md", "content": "a\nb\n"})[0]
    change_id = store.list_changes("s_test")[0]["id"]

    res = client.post(f"/api/changes/{change_id}/revert")
    assert res.status_code == 200
    body = res.json()
    assert body["action"] == "deleted" and body["path"] == "made.md"
    assert not (ws / "made.md").exists()
    # 撤销本身也是一条改动，所以能再撤回来
    tools_used = [c["tool"] for c in store.list_changes("s_test")]
    assert tools_used[0] == "revert"


def test_revert_edit_restores_content(api):
    client, ws, store = api
    assert run("edit_file", {"path": "a.txt", "old": "line2", "new": "改过了"})[0]
    assert "改过了".encode() in (ws / "a.txt").read_bytes()

    change_id = store.list_changes("s_test")[0]["id"]
    assert client.post(f"/api/changes/{change_id}/revert").json()["action"] == "wrote"
    assert (ws / "a.txt").read_bytes() == b"line1\nline2\nline3\n"


def test_revert_refuses_when_file_changed_afterwards(api):
    client, ws, store = api
    assert run("edit_file", {"path": "a.txt", "old": "line2", "new": "改过了"})[0]
    change_id = store.list_changes("s_test")[0]["id"]

    (ws / "a.txt").write_bytes(b"someone else wrote this\n")
    res = client.post(f"/api/changes/{change_id}/revert")
    assert res.status_code == 409
    assert "又被改过" in res.json()["detail"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "someone else wrote this\n"


def test_revert_unknown_change(api):
    client, _, _ = api
    assert client.post("/api/changes/c_nope/revert").status_code == 404


def test_revert_twice_is_refused(api):
    client, ws, store = api
    assert run("write_file", {"path": "twice.md", "content": "x\n"})[0]
    change_id = store.list_changes("s_test")[0]["id"]
    assert client.post(f"/api/changes/{change_id}/revert").status_code == 200
    assert not (ws / "twice.md").exists()
    assert client.post(f"/api/changes/{change_id}/revert").status_code == 409


def test_edit_file_identical_old_new_fails(env):
    """old 与 new 相同 = 空改动，必须报失败且不落改动记录。"""
    ws, store = env
    ok, out = run("edit_file", {"path": "a.txt", "old": "line2", "new": "line2"})
    assert not ok and "不会有任何变化" in out
    assert store.list_changes("s_test") == []
    assert (ws / "a.txt").read_bytes() == b"line1\nline2\nline3\n"


def test_edit_file_returns_verification(env):
    """改完必须回一行结构校验，让「改没改到」可核对。"""
    _, _ = env
    ok, out = run("edit_file", {"path": "a.txt", "old": "line2", "new": "**line2**"})
    assert ok
    assert "校验：" in out and "加粗" in out and "字节" in out



def test_write_file_refuses_massive_shrink(env):
    """把长文档整份覆盖成一小段 = 误操作，必须拒绝。"""
    ws, store = env
    big = "内容行" * 800          # 2400 字
    (ws / "doc.md").write_text(big, encoding="utf-8")
    ok, out = run("write_file", {"path": "doc.md", "content": "# 标题"})
    assert not ok and "拒绝整份覆盖" in out
    assert (ws / "doc.md").read_text(encoding="utf-8") == big
    assert store.list_changes("s_test") == []


def test_write_file_refuses_massive_shrink(env):
    """把长文档整份覆盖成一小段 = 误操作，必须拒绝。"""
    ws, store = env
    big = "内容行" * 800          # 2400 字
    (ws / "doc.md").write_text(big, encoding="utf-8")
    ok, out = run("write_file", {"path": "doc.md", "content": "# 标题"})
    assert not ok and "拒绝整份覆盖" in out
    assert (ws / "doc.md").read_text(encoding="utf-8") == big
    assert store.list_changes("s_test") == []
