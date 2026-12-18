"""ReAct 循环的行为测试：用假 Provider 脚本化每一步的事件。

真模型不可控，但循环的正确性（是否真的多请求了一轮、回填的消息对不对、
步数上限是否生效、usage/end 是否只发一次）必须能被断言。
"""

from __future__ import annotations

import pytest

from app.agent import loop
from app.core.config import ModelConfig
from app.core.events import End, ErrorEvent, TextDelta, ToolCall, ToolResult, Usage
from app.core.types import ChatMessage


class FakeProvider:
    def __init__(self, script: list[list]) -> None:
        self.script = script
        self.calls: list[tuple[list[ChatMessage], object]] = []

    async def chat_stream(self, messages, opts):
        self.calls.append((list(messages), opts))
        index = len(self.calls) - 1
        step = self.script[index] if index < len(self.script) else [End(reason="stop")]
        for ev in step:
            yield ev


def make_cfg(**kw) -> ModelConfig:
    base = dict(
        id="test/model",
        model="test-model",
        label="测试",
        provider_id="test",
        provider_label="测试后端",
        kind="openai-compat",
        base_url="http://127.0.0.1:9/v1",
        context_window=8192,
        max_tokens=512,
        tools=True,
        max_steps=4,
    )
    base.update(kw)
    return ModelConfig(**base)


async def collect(cfg: ModelConfig, messages: list[ChatMessage]) -> list:
    return [ev async for ev in loop.run_turn(cfg, messages)]


def kinds(events: list) -> list[str]:
    return [ev.TYPE for ev in events]


def patch(monkeypatch, provider: FakeProvider) -> FakeProvider:
    monkeypatch.setattr(loop, "get_provider", lambda cfg: provider)
    return provider


async def test_two_step_tool_roundtrip(monkeypatch):
    fake = patch(monkeypatch, FakeProvider([
        [
            TextDelta("我先算一下。"),
            ToolCall(id="c1", name="calc", args='{"expr": "6*7"}'),
            Usage(prompt_tokens=10, completion_tokens=5, ttft_ms=120),
            End(reason="tool_calls"),
        ],
        [
            TextDelta("答案是 42。"),
            Usage(prompt_tokens=20, completion_tokens=8, ttft_ms=90),
            End(reason="stop"),
        ],
    ]))

    events = await collect(make_cfg(), [ChatMessage(role="user", content="6*7 等于几")])

    assert len(fake.calls) == 2
    assert kinds(events) == [
        "text", "tool_call", "tool_result", "text", "usage", "end",
    ]
    result = next(ev for ev in events if isinstance(ev, ToolResult))
    assert result.ok and "42" in result.content and result.id == "c1"

    # 第二次请求必须带上前一轮的 assistant(tool_calls) + tool 结果，顺序不能乱
    second = fake.calls[1][0]
    roles = [m.role for m in second]
    assert roles[-2:] == ["assistant", "tool"]
    assistant = second[-2]
    assert assistant.tool_calls and assistant.tool_calls[0]["id"] == "c1"
    assert assistant.tool_calls[0]["function"]["name"] == "calc"
    tool_msg = second[-1]
    assert tool_msg.tool_call_id == "c1" and "42" in tool_msg.content

    # usage 跨步累加、end 只发一次
    usage = next(ev for ev in events if isinstance(ev, Usage))
    assert usage.prompt_tokens == 30 and usage.completion_tokens == 13
    assert usage.ttft_ms == 120                      # 取首步首字，不累加
    assert sum(1 for ev in events if isinstance(ev, End)) == 1
    assert events[-1].reason == "stop"


async def test_no_tool_calls_is_single_request(monkeypatch):
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("直接回答"), Usage(prompt_tokens=3, completion_tokens=2), End(reason="stop")],
    ]))
    events = await collect(make_cfg(), [ChatMessage(role="user", content="hi")])
    assert len(fake.calls) == 1
    assert "tool_call" not in kinds(events)
    assert events[-1].reason == "stop"


async def test_step_limit_stops_and_marks_tool_limit(monkeypatch):
    loop_step = [
        ToolCall(id="", name="calc", args='{"expr": "1+1"}'),
        End(reason="tool_calls"),
    ]
    fake = patch(monkeypatch, FakeProvider([loop_step, loop_step, loop_step, loop_step]))

    events = await collect(make_cfg(max_steps=2), [ChatMessage(role="user", content="一直算")])

    assert len(fake.calls) == 2
    assert events[-1].reason == "tool_limit"
    results = [ev for ev in events if isinstance(ev, ToolResult)]
    assert len(results) == 2
    # 上游没给 id 时要补本地 id，且两次不能撞车
    assert len({r.id for r in results}) == 2


async def test_error_event_aborts_without_second_request(monkeypatch):
    fake = patch(monkeypatch, FakeProvider([
        [ErrorEvent(code="upstream_http", message="炸了"), End(reason="error")],
    ]))
    events = await collect(make_cfg(), [ChatMessage(role="user", content="hi")])
    assert len(fake.calls) == 1
    assert events[-1].reason == "error"
    assert kinds(events)[-2] == "error"


async def test_tools_not_offered_when_disabled(monkeypatch):
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("ok"), End(reason="stop")],
    ]))
    await collect(make_cfg(tools=False), [ChatMessage(role="user", content="hi")])
    _, opts = fake.calls[0]
    assert opts.tools is None


async def test_tools_offered_when_enabled(monkeypatch):
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("ok"), End(reason="stop")],
    ]))
    await collect(make_cfg(tools=True), [ChatMessage(role="user", content="hi")])
    _, opts = fake.calls[0]
    assert opts.tools and any(t["function"]["name"] == "calc" for t in opts.tools)


async def test_realtime_intent_forces_fetch_round(monkeypatch):
    """天气类问题没 fetch 过正文就想结束 → 必须再跑一轮强制取证。"""
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("苏州今天多云，22 度。"), End(reason="stop")],
        [TextDelta("我无法获取实时数据。"), End(reason="stop")],
    ]))

    events = await collect(make_cfg(), [ChatMessage(role="user", content="苏州天气怎么样")])

    assert len(fake.calls) == 2
    second = fake.calls[1][0]
    assert any(m.role == "system" and "fetch" in m.content for m in second)
    # 旧回答必须作废，否则最终消息里会出现两段天气
    assert kinds(events).count("text_reset") == 1
    assert events[-1].reason == "stop"


async def test_repeat_answer_triggers_nudge(monkeypatch):
    """与上一轮几乎相同的回答不能直接收尾，要再给一次换策略的机会。"""
    same = "这是上一轮已经给过的完整回答，内容足够长，用来触发重复检测。" * 3
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta(same), End(reason="stop")],
        [TextDelta("换一个策略。"), End(reason="stop")],
    ]))
    history = [
        ChatMessage(role="user", content="解释一下"),
        ChatMessage(role="assistant", content=same),
        ChatMessage(role="user", content="再说一遍"),
    ]

    events = await collect(make_cfg(), history)

    assert len(fake.calls) == 2
    second = fake.calls[1][0]
    assert any(m.role == "system" and "几乎相同" in m.content for m in second)
    assert kinds(events).count("text_reset") == 1
