"""P1 历史压缩：阈值、保留窗口与摘要落库的前置逻辑。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.agent import compact


def cfg() -> SimpleNamespace:
    return SimpleNamespace(context_window=1000, max_tokens=100, extra_body={})


def hist(n: int = 10) -> list[dict]:
    return [
        {"id": i, "role": "user" if i % 2 else "assistant", "content": "啊" * 300}
        for i in range(1, n + 1)
    ]


def test_skips_short_history():
    out, summary, upto = asyncio.run(compact.maybe_compact(cfg(), hist(4)))
    assert len(out) == 4 and summary == "" and upto is None


def test_skips_when_not_enough_to_split(monkeypatch):
    async def fake(_cfg, _prompt):  # 不该被调用
        raise AssertionError("不应触发摘要")

    monkeypatch.setattr(compact, "_summarize", fake)
    out, summary, upto = asyncio.run(compact.maybe_compact(cfg(), hist(6)))
    assert len(out) == 6 and summary == "" and upto is None


def test_compacts_older_history(monkeypatch):
    async def fake(_cfg, _prompt):
        return "摘要内容"

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = hist(10)
    out, summary, upto = asyncio.run(compact.maybe_compact(cfg(), rows))
    assert summary == "摘要内容"
    assert out == rows[-compact.KEEP_RECENT:]
    assert upto == rows[-compact.KEEP_RECENT - 1]["id"]   # 覆盖到被压缩的最后一条


def test_falls_back_when_summary_fails(monkeypatch):
    async def fake(_cfg, _prompt):
        return ""

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = hist(10)
    out, summary, upto = asyncio.run(compact.maybe_compact(cfg(), rows))
    assert out == rows and summary == "" and upto is None


def big_cfg() -> SimpleNamespace:
    """大窗口模型：单靠 token 占比触发不了，用来验证按轮数滑动。"""
    return SimpleNamespace(context_window=100000, max_tokens=1000, extra_body={})


def turns(n: int, content: str) -> list[dict]:
    rows: list[dict] = []
    for i in range(1, n + 1):
        rows.append({"id": 2 * i - 1, "role": "user", "content": content})
        rows.append({"id": 2 * i, "role": "assistant", "content": content})
    return rows


def test_triggers_by_turn_count_even_below_token_ratio(monkeypatch):
    async def fake(_cfg, _prompt):
        return "摘要内容"

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = turns(compact.TRIGGER_TURNS, "啊" * 100)      # 24 条，token 远低于 50% 预算
    assert compact.history_tokens(rows) < compact.usable_budget(big_cfg()) * compact.TRIGGER_RATIO
    out, summary, upto = asyncio.run(compact.maybe_compact(big_cfg(), rows))
    assert summary == "摘要内容"
    assert out == rows[-compact.KEEP_RECENT:]
    assert upto == rows[-compact.KEEP_RECENT - 1]["id"]


def test_skips_turn_trigger_when_history_tiny(monkeypatch):
    async def fake(_cfg, _prompt):
        raise AssertionError("历史太小不该摘要")

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = turns(compact.TRIGGER_TURNS, "嗯")             # 轮数够，但整段才几十 token
    out, summary, upto = asyncio.run(compact.maybe_compact(big_cfg(), rows))
    assert out == rows and summary == "" and upto is None


def test_first_summary_anchors_initial_request(monkeypatch):
    """首次压缩要把用户最初的请求原文带进提示词，避免目标被稀释。"""
    seen: list[str] = []

    async def fake(_cfg, prompt):
        seen.append(prompt)
        return "摘要"

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = hist(10)
    rows[0] = {"id": 1, "role": "user", "content": "把这个仓库的登录页改成暗色"}
    asyncio.run(compact.maybe_compact(cfg(), rows))
    assert "把这个仓库的登录页改成暗色" in seen[0]
    assert "用户最初请求的原文" in seen[0]


def test_later_summary_drops_anchor(monkeypatch):
    """已有摘要时不再重复塞锚点（目标已在 previous 里）。"""
    seen: list[str] = []

    async def fake(_cfg, prompt):
        seen.append(prompt)
        return "摘要"

    monkeypatch.setattr(compact, "_summarize", fake)
    rows = hist(10)
    rows[0] = {"id": 1, "role": "user", "content": "把这个仓库的登录页改成暗色"}
    asyncio.run(compact.maybe_compact(cfg(), rows, previous="旧摘要"))
    # 锚点槽位是（无）；原文只应出现在对话正文里，不该重复塞进锚点
    anchor_slot = seen[0].split("需要合并进摘要的历史对话：")[0].split("已有摘要（可能为空）：")[1]
    assert "把这个仓库的登录页改成暗色" not in anchor_slot
    assert "旧摘要" in anchor_slot
