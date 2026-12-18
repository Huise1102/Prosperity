"""shell 工具、（按文件）整组撤销、改动聚合的边界测试。"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from app.agent import approvals, changes as change_log, tools
from app.store.db import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_bytes(b"line1\nline2\n")
    store = Store(tmp_path / "t.db")
    monkeypatch.setenv("HARNESS_WORKSPACE", str(ws))
    monkeypatch.setattr(change_log, "get_store", lambda: store)
    approvals._pending.clear()
    yield ws, store
    approvals._pending.clear()


def ctx(permission: str, events: list, interactive: bool = True):
    async def emit(ev) -> None:
        events.append(ev)

    return tools.set_context(
        session_id="s_test",
        run_id="r_test",
        permission=permission,
        changes=[],
        interactive=interactive,
        emit=emit,
    )


def run(name: str, args: dict, permission: str = "workspace") -> tuple[bool, str]:
    """每次调用前自己设好上下文。

    不依赖 fixture 里 set 的 ContextVar：`asyncio.run` 会在上下文副本里跑协程，
    pytest 的 fixture 上下文与测试体之间不保证同一条链，跨过去就读到空值。
    """
    token = tools.set_context(
        session_id="s_test",
        run_id="r_test",
        permission=permission,
        changes=[],
        interactive=False,
    )
    try:
        return asyncio.run(tools.call(name, json.dumps(args)))
    finally:
        tools.reset_context(token)


# ── shell 工具 ────────────────────────────────────────────

def test_shell_hidden_in_readonly():
    names = [t["function"]["name"] for t in tools.schemas("readonly")]
    assert "run_shell" not in names
    assert "run_shell" in [t["function"]["name"] for t in tools.schemas("workspace")]


def test_shell_runs_when_permitted(env):
    ws, _ = env
    events: list = []
    ok, out = run("run_shell", {"command": "echo hello-shell"}, permission="full")
    assert ok and "hello-shell" in out and "exit=0" in out
    assert events == []                       # 完全访问不弹审批


def test_shell_needs_approval(env):
    ws, _ = env
    events: list = []
    token = ctx("workspace", events)
    try:
        async def main():
            task = asyncio.create_task(
                tools.call("run_shell", json.dumps({"command": "echo gated"}))
            )
            for _ in range(100):
                if approvals.waiting():
                    break
                await asyncio.sleep(0.01)
            assert events and events[0].tool == "run_shell"
            approvals.resolve(approvals.waiting()[0]["id"], True)
            return await task

        ok, out = asyncio.run(main())
    finally:
        tools.reset_context(token)

    assert ok and "gated" in out


def test_shell_denied_does_not_execute(env):
    ws, _ = env
    events: list = []
    token = ctx("workspace", events)
    try:
        async def main():
            task = asyncio.create_task(
                tools.call("run_shell", json.dumps({"command": "echo x > blocked.txt"}))
            )
            for _ in range(100):
                if approvals.waiting():
                    break
                await asyncio.sleep(0.01)
            approvals.resolve(approvals.waiting()[0]["id"], False)
            return await task

        ok, out = asyncio.run(main())
    finally:
        tools.reset_context(token)

    assert not ok and "没有批准" in out
    assert not (ws / "blocked.txt").exists()


def test_shell_timeout_kills(env, monkeypatch):
    ws, _ = env
    monkeypatch.setattr(tools, "SHELL_TIMEOUT", 0.4)
    ok, out = run(
        "run_shell",
        {"command": f'"{sys.executable}" -c "import time; time.sleep(5)"'},
        permission="full",
    )
    assert not ok and "超" in out


def test_shell_cwd_escape_blocked(env):
    ok, out = run("run_shell", {"command": "echo hi", "cwd": "../../Windows"}, permission="full")
    assert not ok and "越界" in out


# ── 聚合与整组撤销 ────────────────────────────────────────

@pytest.fixture
def api(env, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import changes as changes_api
    from app.main import app

    ws, store = env
    monkeypatch.setattr(changes_api, "get_store", lambda: store)
    with TestClient(app) as client:
        yield client, ws, store


def _edit(path: str, old: str, new: str) -> None:
    assert run("edit_file", {"path": path, "old": old, "new": new})[0]


def test_grouped_by_file(api):
    client, ws, store = api
    _edit("a.txt", "line1", "LINE1")
    _edit("a.txt", "line2", "LINE2")
    assert run("write_file", {"path": "b.txt", "content": "x\n"})[0]

    body = client.get("/api/changes/grouped?session_id=s_test").json()
    from app.agent import tools as _t
    print("DEBUG ctx:", {k: v for k, v in _t._CTX.get().items() if k != "emit" and k != "changes"})
    print("DEBUG row session:", [r["session_id"] for r in store.changes_full("")] if False else
          [dict(r)["session_id"] for r in store._conn.execute("select session_id from changes")])
    print("DEBUG session rows:", len(store.list_changes("s_test", 50)))
    print("DEBUG body:", body)
    files = {f["path"]: f for f in body["files"]}
    assert set(files) == {"a.txt", "b.txt"}
    assert files["a.txt"]["count"] == 2
    assert files["a.txt"]["added"] == 2 and files["a.txt"]["removed"] == 2
    assert files["b.txt"]["created"] is True
    assert len(files["a.txt"]["changes"]) == 2


def test_revert_file_restores_earliest(api):
    client, ws, store = api
    _edit("a.txt", "line1", "LINE1")
    _edit("a.txt", "LINE1", "FINAL")
    assert (ws / "a.txt").read_text(encoding="utf-8").startswith("FINAL")

    body = client.post("/api/changes/revert-file?session_id=s_test&path=a.txt").json()
    assert body["reverted"][0]["action"] == "wrote"
    assert (ws / "a.txt").read_bytes() == b"line1\nline2\n"
    # 撤销本身记了一条
    assert store.list_changes("s_test")[0]["tool"] == "revert"


def test_revert_all_handles_mixed(api):
    client, ws, store = api
    _edit("a.txt", "line2", "LINE2")
    assert run("write_file", {"path": "new.txt", "content": "hi\n"})[0]

    body = client.post("/api/changes/revert-all?session_id=s_test").json()
    actions = {r["path"]: r["action"] for r in body["reverted"]}
    assert actions == {"a.txt": "wrote", "new.txt": "deleted"}
    assert (ws / "a.txt").read_bytes() == b"line1\nline2\n"
    assert not (ws / "new.txt").exists()


def test_revert_same_session_twice_is_noop(api):
    client, ws, store = api
    _edit("a.txt", "line2", "LINE2")

    first = client.post("/api/changes/revert-all?session_id=s_test").json()
    assert first["reverted"] and not first["skipped"]

    second = client.post("/api/changes/revert-all?session_id=s_test").json()
    assert second["reverted"] == []
    assert all("已经撤销过" in s["reason"] for s in second["skipped"])
    assert (ws / "a.txt").read_bytes() == b"line1\nline2\n"


def test_revert_all_skips_conflicts(api):
    client, ws, store = api
    _edit("a.txt", "line2", "LINE2")
    (ws / "a.txt").write_bytes(b"hand edited\n")          # 模拟人工又改过

    body = client.post("/api/changes/revert-all?session_id=s_test").json()
    assert body["reverted"] == []
    assert "不是最后一次改完的样子" in body["skipped"][0]["reason"]
    assert (ws / "a.txt").read_bytes() == b"hand edited\n"


def test_revert_requires_session(api):
    client, _, _ = api
    assert client.post("/api/changes/revert-all").status_code == 422
