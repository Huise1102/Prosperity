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
