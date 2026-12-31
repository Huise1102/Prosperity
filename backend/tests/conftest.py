"""测试公共隔离：整个测试会话共用一个临时库。

为什么需要：`store.db` 是进程内单例，`init_store()` 只生效一次。此前几个测试各自
`monkeypatch.setenv("HARNESS_DB", ...)`，但第一个 TestClient 起来后单例就固定了，
后面的测试其实写进了 `data/harness.db`——测试会往真实会话列表里塞垃圾。
这里在收集阶段就把库指到临时目录并清空单例，之后谁都不会碰到真实数据。
"""

from __future__ import annotations

import os

import pytest

from app.store import db as store_mod


@pytest.fixture(scope="session", autouse=True)
def isolate_database(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "test.db"
    os.environ["HARNESS_DB"] = str(path)
    store_mod._store = None
    yield path
    store_mod._store = None


@pytest.fixture(scope="session", autouse=True)
def isolate_workspace(tmp_path_factory):
    """工作区隔离：用户界面上切过的目录不该影响测试，测试也不能改用户的选择。

    - `HARNESS_WORKSPACE` 钉回仓库根（多数用例按仓库结构断言）；
    - 工作区状态文件（记住上次选择）指到临时目录，测试的切换不会覆盖用户真实状态。
    """
    from app.core.config import REPO_ROOT
    from app.core import workspace as ws_mod

    state = tmp_path_factory.mktemp("ws") / "workspace.json"
    saved = {k: os.environ.get(k) for k in ("HARNESS_WORKSPACE", "HARNESS_WORKSPACE_STATE")}
    os.environ["HARNESS_WORKSPACE"] = str(REPO_ROOT)
    os.environ["HARNESS_WORKSPACE_STATE"] = str(state)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    ws_mod.load_state()
