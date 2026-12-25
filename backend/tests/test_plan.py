"""任务清单：工具校验、标记渲染、状态保存与落库回读。"""

from __future__ import annotations

import asyncio
import json

from app.agent import tools
from app.store.db import Store


def run_plan(args: dict, plan: list | None = None) -> tuple[bool, str, list[dict[str, str]]]:
    """在带 plan 桶的上下文里调用 todo_write，返回 (ok, 输出, 当前清单)。

    桶可以复用：同一份 plan 跨多次调用，才能验证「坏参数不改坏已有清单」。
    """
    plan = plan if plan is not None else []

    async def emit(_ev) -> None:
        return None

    token = tools.set_context(
        session_id="s_plan", run_id="r_plan", permission="workspace",
        changes=[], plan=plan, interactive=False, emit=emit,
    )
    try:
        ok, out = asyncio.run(tools.call("todo_write", json.dumps(args, ensure_ascii=False)))
        return ok, out, tools.current_plan()
    finally:
        tools.reset_context(token)


def test_write_and_render_marks():
    ok, out, plan = run_plan({
        "items": [
            {"content": "读代码"},
            {"content": "改文件", "status": "in_progress"},
            {"content": "跑测试", "status": "completed"},
        ]
    })
    assert ok
    assert [i["content"] for i in plan] == ["读代码", "改文件", "跑测试"]
    assert plan[0]["status"] == "pending"          # 不传 status 默认 pending
    assert out.startswith("任务清单（1/3 完成）")
    assert "[ ] 读代码" in out and "[~] 改文件" in out and "[x] 跑测试" in out


def test_rejects_bad_items_without_touching_state():
    plan: list = []
    assert run_plan({"items": [{"content": "保住这一条"}]}, plan)[0]

    for bad in (
        {},
        {"items": []},
        {"items": "读代码"},
        {"items": [{}]},
        {"items": [{"content": "  "}]},
        {"items": [{"content": "x" * 201}]},
        {"items": [{"content": "ok", "status": "done"}]},
        {"items": [{"content": f"第{i}项"} for i in range(21)]},
    ):
        ok, _, current = run_plan(bad, plan)
        assert not ok, bad
        # 校验失败不能把上一份清单改坏
        assert [i["content"] for i in current] == ["保住这一条"], bad


def test_plan_roundtrips_through_store(tmp_path):
    store = Store(tmp_path / "plan.db")
    sid = store.create_session("清单", "test-model")["id"]
    items = [{"content": "读代码", "status": "completed"},
             {"content": "改文件", "status": "in_progress"}]
    store.add_message(sid, "assistant", "先做这两件", plan=json.dumps(items, ensure_ascii=False))
    rows = store.messages(sid)
    assert rows[-1]["plan"] == items
    # 没存清单的消息解析成 None，而不是空 dict 或字符串
    store.add_message(sid, "user", "继续")
    assert store.messages(sid)[-1]["plan"] is None
