"""ReAct 循环的行为测试：用假 Provider 脚本化每一步的事件。

真模型不可控，但循环的正确性（是否真的多请求了一轮、回填的消息对不对、
步数上限是否生效、usage/end 是否只发一次）必须能被断言。
"""

from __future__ import annotations

import asyncio

import pytest

from app.agent import checks, loop
from app.agent.trace import Trace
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


async def collect(cfg: ModelConfig, messages: list[ChatMessage], **kw) -> list:
    return [ev async for ev in loop.run_turn(cfg, messages, **kw)]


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


def test_unsupported_numbers_only_flags_multi_digit_claims():
    evidence = '宿迁 晴 -1~4℃ 湿度 41% 北风 3级'
    # 编造的 85 被抓出来，正文里的 41 不算；单个数字（序号/量级）不追究
    assert loop._unsupported_numbers('气温3℃，湿度85%，体感-1℃', evidence) == ['85']
    # 没有工具输出时不做判断
    assert loop._unsupported_numbers('湿度 85%', '') == []


async def test_plan_tool_pushes_event_and_reminds_next_round(monkeypatch):
    """todo_write 之后：推送 plan 事件、下一轮 prompt 带上清单、Trace 有 plan 节点。"""
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(
                id="c1",
                name="todo_write",
                args='{"items": [{"content": "读代码"}, {"content": "改文件"}]}',
            ),
            End(reason="tool_calls"),
        ],
        [TextDelta("做完了"), End(reason="stop")],
    ]))

    trace = Trace(run_id="r_plan", session_id="s_plan")
    events = [
        ev async for ev in loop.run_turn(
            make_cfg(max_steps=4),
            [ChatMessage(role="user", content="帮我重构一下")],
            trace=trace,
        )
    ]

    plans = [ev for ev in events if ev.TYPE == "plan"]
    assert plans and plans[0].items[0]["content"] == "读代码"

    # 第二轮请求里必须带清单提醒（工具结果会被上下文清理抹掉）
    second = fake.calls[1][0]
    assert any(m.role == "system" and "当前任务清单" in m.content for m in second)
    assert any(n["node"] == "plan" for n in trace.nodes)
    assert events[-1].reason == "stop"


async def test_write_triggers_checks_and_retry(monkeypatch):
    """写盘成功后要自动跑检查；失败就把摘要回灌并再给一轮，Trace 里要留痕。"""
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(id="c1", name="write_file", args='{"path": "a.py", "content": "x"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("已按报错修好。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, "已写入"

    async def fake_run(items, **kw):
        return False, "FAILED tests/test_a.py::test_b", [{"name": "后端测试", "ok": False}]

    monkeypatch.setattr(loop.tools, "call", fake_call)
    monkeypatch.setattr(loop.checks, "discover", lambda changed: [
        checks.Check(cmd="pytest -q", cwd="backend")
    ])
    monkeypatch.setattr(loop.checks, "run", fake_run)

    trace = Trace(run_id="r_test", session_id="s_test")
    events = [
        ev async for ev in loop.run_turn(
            make_cfg(max_steps=4),
            [ChatMessage(role="user", content="改一下 a.py")],
            permission="workspace",
            trace=trace,
        )
    ]

    # 写盘那一轮不会直接收尾：检查失败后会带着摘要再请求一轮
    assert len(fake.calls) == 2
    second = fake.calls[1][0]
    assert any(m.role == "system" and "自动检查" in m.content for m in second)
    assert any(n["node"] == "checks" and n["output"]["ok"] is False for n in trace.nodes)
    assert any(
        n["node"] == "guard" and n["input"]["reason"] == "checks" for n in trace.nodes
    )
    assert events[-1].reason == "stop"


async def test_readonly_permission_skips_checks(monkeypatch):
    """只读权限下不跑检查：这种会话本来就不该有写盘动作。"""
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(id="c1", name="write_file", args='{"path": "a.py", "content": "x"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("完成。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, "已写入"

    def boom(changed):
        raise AssertionError("只读权限不应触发自动检查")

    monkeypatch.setattr(loop.tools, "call", fake_call)
    monkeypatch.setattr(loop.checks, "discover", boom)

    await collect(
        make_cfg(max_steps=4),
        [ChatMessage(role="user", content="改一下 a.py")],
        permission="readonly",
    )
    assert len(fake.calls) == 2


async def test_read_only_batch_runs_concurrently(monkeypatch):
    """同批只读调用必须并发：三条都先进入执行，才轮到出结果。"""
    order: list[str] = []

    async def fake_call(name, args):
        order.append(f"enter {name}")
        for _ in range(3):
            await asyncio.sleep(0)
        order.append(f"exit {name}")
        return True, f"{name} 的结果"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    calls = [
        ToolCall(id=f"c{i}", name="read_file", args=f'{{"path": "f{i}.txt"}}')
        for i in range(3)
    ]
    patch(monkeypatch, FakeProvider([
        [*calls, End(reason="tool_calls")],
        [TextDelta("好了"), End(reason="stop")],
    ]))

    events = await collect(
        make_cfg(max_steps=3), [ChatMessage(role="user", content="读三个文件")]
    )
    enters = [i for i, x in enumerate(order) if x.startswith("enter")]
    exits = [i for i, x in enumerate(order) if x.startswith("exit")]
    assert len(enters) == 3 and len(exits) == 3
    assert max(enters) < min(exits)          # 交叉进入再退出 = 真并发
    # 结果事件仍按模型给出的调用顺序发，前端卡片不会乱序
    assert [ev.id for ev in events if ev.TYPE == "tool_result"] == ["c0", "c1", "c2"]


async def test_write_batch_stays_serial(monkeypatch):
    """写盘要按顺序落、还可能弹审批，绝不能并发。"""
    order: list[str] = []

    async def fake_call(name, args):
        order.append("enter")
        await asyncio.sleep(0)
        order.append("exit")
        return True, "ok"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    monkeypatch.setattr(loop.checks, "discover", lambda changed: [])
    calls = [
        ToolCall(id=f"w{i}", name="write_file", args=f'{{"path": "f{i}.md", "content": "x"}}')
        for i in range(2)
    ]
    patch(monkeypatch, FakeProvider([
        [*calls, End(reason="tool_calls")],
        [TextDelta("好了"), End(reason="stop")],
    ]))

    await collect(make_cfg(max_steps=3), [ChatMessage(role="user", content="改两个文件")])
    assert order == ["enter", "exit", "enter", "exit"]


async def test_identical_tool_call_reuses_cached_result(monkeypatch):
    """同一调用重复出现时复用上次结果，并在重复两次后注入纠正提示。"""
    seen: list[str] = []

    async def fake_call(name, args):
        seen.append(args)
        return True, "文件内容"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    patch(monkeypatch, FakeProvider([
        [ToolCall(id="c1", name="read_file", args='{"path": "a.md"}'), End(reason="tool_calls")],
        [ToolCall(id="c2", name="read_file", args='{"path": "a.md"}'), End(reason="tool_calls")],
        [ToolCall(id="c3", name="read_file", args='{"path": "a.md"}'), End(reason="tool_calls")],
        [TextDelta("好了"), End(reason="stop")],
    ]))

    trace = Trace(run_id="r_rep", session_id="s_rep")
    events = [ev async for ev in loop.run_turn(
        make_cfg(max_steps=6), [ChatMessage(role="user", content="读 a.md")], trace=trace,
    )]
    # 只有第一次真的执行；后两次直接吃缓存，不再碰工具
    assert len(seen) == 1
    results = [ev for ev in events if ev.TYPE == "tool_result"]
    assert "复用上次结果" in results[1].content
    assert any(n["node"] == "guard" and n["input"].get("reason") == "repeat_tool"
               for n in trace.nodes)


async def test_repeat_beyond_limit_stops_executing(monkeypatch):
    """重复超过上限后返回「已停止执行」，让模型换参数或直接回答。"""
    seen: list[str] = []

    async def fake_call(name, args):
        seen.append(args)
        return True, "文件内容"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    patch(monkeypatch, FakeProvider([
        [ToolCall(id=f"c{i}", name="read_file", args='{"path": "a.md"}'), End(reason="tool_calls")]
        for i in range(loop.REPEAT_TOOL_MAX + 1)
    ] + [[TextDelta("好了"), End(reason="stop")]]))

    events = await collect(
        make_cfg(max_steps=8), [ChatMessage(role="user", content="读 a.md")]
    )
    assert len(seen) == 1
    results = [ev for ev in events if ev.TYPE == "tool_result"]
    assert "已停止执行" in results[-1].content


def test_unsupported_places_filters_generic_and_supported():
    """地名粗筛：泛称放过、用户说过的放过，凭空出现的才拦。"""
    assert loop._unsupported_places("赤坎区今天阴，14~18℃。", "今天天气怎么样") == ["赤坎"]
    # 实测踩过：「今天湛江赤坎区…」整块被正则吃掉，前两字「今天」又和用户的话撞上
    assert loop._unsupported_places(
        "今天湛江赤坎区的天气为阴天。", "今天天气怎么样"
    ) == ["湛江赤坎"]
    assert loop._unsupported_places("湛江赤坎区阴。", "湛江天气怎么样") == []
    assert loop._unsupported_places("宿迁市今天晴。", "宿迁今天天气怎么样") == []
    assert loop._unsupported_places("园区里阴天。", "今天天气怎么样") == []
    # 实测踩过：正则把虚词黏进地名，切出「当前苏」「于天气网的苏」两个伪地名，
    # 用户明明说了苏州却触发地点闸，白跑一轮
    assert loop._unsupported_places(
        "当前苏州的天气情况如下：3℃，北风 3 级。", "苏州天气"
    ) == []
    assert loop._unsupported_places("以上信息来自苏州天气预报。", "苏州天气") == []


def test_wants_create_matches_new_program_requests():
    """「写一个贪吃蛇游戏」= 新建产出物；问代码含义、改已有文件都不算。"""
    def hist(text: str) -> list[ChatMessage]:
        return [ChatMessage(role="user", content=text)]

    assert loop._wants_create(hist("一个程序写一个贪吃蛇游戏"))
    assert loop._wants_create(hist("帮我写个 Python 脚本"))
    assert loop._wants_create(hist("做一个网页"))
    assert not loop._wants_create(hist("这个程序是干嘛的"))
    assert not loop._wants_create(hist("解释一下这段代码"))


async def test_create_guard_forces_file_when_code_only_pasted(monkeypatch):
    """只要贴代码不建文件 → 打回一轮，要求 write_file；第二轮真写盘就放行。"""
    code = "```python\nprint('hi')\n```"
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta(f"给你写好了：\n{code}"), End(reason="stop")],
        [
            ToolCall(id="c1", name="write_file", args='{"path": "snake.py", "content": "x"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("已写入 snake.py，运行：python snake.py"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, "已写入"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    trace = Trace(run_id="r", session_id="s", model="test-model")

    events = await collect(
        make_cfg(max_steps=4),
        [ChatMessage(role="user", content="一个程序写一个贪吃蛇游戏")],
        trace=trace,
    )

    assert any(
        n["node"] == "guard" and n["input"].get("reason") == "create" for n in trace.nodes
    )
    assert kinds(events).count("text_reset") == 1
    # 纠正提示必须真的进了下一轮 prompt
    nudge = "".join(m.content for m in fake.calls[1][0] if m.role == "system")
    assert "没有创建任何文件" in nudge
    assert events[-1].reason == "stop"


async def test_oversize_shell_command_nudges_to_write_file(monkeypatch):
    """run_shell 因命令过长失败 → 提示先落盘再执行，而不是让用户自己存文件。"""
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(id="c1", name="run_shell", args='{"command": "python -c \\"x\\""}'),
            End(reason="tool_calls"),
        ],
        [
            ToolCall(id="c2", name="write_file", args='{"path": "a.py", "content": "x"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("已写入 a.py。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        if name == "run_shell":
            return False, "工具 run_shell 执行失败：命令过长（>2000 字符）"
        return True, "已写入"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    trace = Trace(run_id="r", session_id="s", model="test-model")

    await collect(
        make_cfg(max_steps=4),
        [ChatMessage(role="user", content="运行一下")],
        trace=trace,
    )

    assert any(
        n["node"] == "guard" and n["input"].get("reason") == "oversize" for n in trace.nodes
    )
    second = fake.calls[1][0]
    assert any(m.role == "system" and "命令过长" in m.content for m in second)


def test_wants_run_only_for_execute_requests():
    """「运行」= 现在就去执行；问方法、澄清、已经跑过都不算。"""
    def hist(text: str) -> list[ChatMessage]:
        return [ChatMessage(role="user", content=text)]

    assert loop._wants_run(hist("运行"))
    assert loop._wants_run(hist("运行一下"))
    assert loop._wants_run(hist("再跑一下"))
    assert not loop._wants_run(hist("怎么运行这个项目"))
    assert not loop._wants_run(hist("为什么跑不起来？"))
    assert not loop._wants_run(hist("写一个贪吃蛇"))
    # 实测误伤：这句话是在澄清，不是在要求再跑一次
    assert not loop._wants_run(hist("没有，运行成功了我自己关掉了而已，但是有个问题"))
    assert not loop._wants_run(hist("刚才运行过了"))


async def test_gui_window_closed_is_not_env_problem(monkeypatch):
    """用户关掉图形窗口后的报错不能被诊断成「环境坏了」。"""
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(id="c1", name="run_shell", args='{"command": "python snake_game.py"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("窗口已关闭，游戏已退出。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, (
            '$ python snake_game.py\n(exit=1, cwd=.)\n'
            '_tkinter.TclError: invalid command name ".!canvas"'
        )

    monkeypatch.setattr(loop.tools, "call", fake_call)
    trace = Trace(run_id="r", session_id="s", model="test-model")

    await collect(make_cfg(max_steps=4), [ChatMessage(role="user", content="运行一下")], trace=trace)

    assert any(
        n["node"] == "guard" and n["input"].get("reason") == "gui_closed" for n in trace.nodes
    )
    second = fake.calls[1][0]
    assert any(m.role == "system" and "不是环境问题" in m.content for m in second)


async def test_run_guard_requires_real_execution(monkeypatch):
    """用户说「运行」，模型只贴命令不执行 → 打回一轮，要求真调 run_shell。"""
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("运行命令如下：\npython snake_game.py"), End(reason="stop")],
        [
            ToolCall(id="c1", name="run_shell", args='{"command": "python snake_game.py"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("已执行，退出码 0。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, "$ python snake_game.py\n(exit=0)"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    trace = Trace(run_id="r", session_id="s", model="test-model")

    events = await collect(
        make_cfg(max_steps=4), [ChatMessage(role="user", content="运行")], trace=trace
    )

    assert any(
        n["node"] == "guard" and n["input"].get("reason") == "run" for n in trace.nodes
    )
    assert kinds(events).count("text_reset") == 1
    nudge = "".join(m.content for m in fake.calls[1][0] if m.role == "system")
    assert "没有成功执行任何命令" in nudge
    assert events[-1].reason == "stop"


def test_asks_clarification_skips_hard_data():
    """追问句才放过实时取证闸；已经在报数据的、或者没在问句的，不算追问。"""
    assert loop.asks_clarification("请问你在哪个城市或地区？")
    # 实测原话：没问号，但是标准追问
    assert loop.asks_clarification(
        "您需要提供具体的地点信息，例如城市或地区，以便查询天气情况。请告知您想查询的地点。"
    )
    assert not loop.asks_clarification("请问你在哪个城市？当地 14℃ 阴。")
    assert not loop.asks_clarification("今天多云。")


async def test_no_city_prompt_does_not_force_search(monkeypatch):
    """用户没说地点：模型先追问就该直接收尾，不能被实时取证闸逼着去 search。"""
    fake = patch(monkeypatch, FakeProvider([
        [TextDelta("请问你在哪个城市？告诉我城市或地区我再查。"), End(reason="stop")],
        [TextDelta("（不应该跑到这一轮）"), End(reason="stop")],
    ]))

    events = await collect(
        make_cfg(max_steps=4), [ChatMessage(role="user", content="今天天气怎么样")]
    )

    assert len(fake.calls) == 1
    assert "tool_call" not in kinds(events)
    assert events[-1].reason == "stop"


async def test_place_guard_retries_when_location_invented(monkeypatch):
    """用户没说地点，回答却套上检索结果的默认城市 → 追加一轮纠正。

    数字都在工具输出里（数字闸不会拦），只有地名是凭空来的，必须由地点闸兜住。
    """
    fake = patch(monkeypatch, FakeProvider([
        [
            ToolCall(id="c1", name="search", args='{"query": "今天天气"}'),
            End(reason="tool_calls"),
        ],
        [TextDelta("湛江赤坎区今天阴，14℃ 至 18℃，湿度 74%。"), End(reason="stop")],
        [TextDelta("请问你在哪个城市？告诉我城市我再查。"), End(reason="stop")],
    ]))

    async def fake_call(name, args):
        return True, "已代为抓取正文：湛江赤坎 15℃ 阴 14 ~ 18℃ 湿度：74%"

    monkeypatch.setattr(loop.tools, "call", fake_call)
    trace = Trace(run_id="r", session_id="s", model="test-model")

    events = await collect(
        make_cfg(max_steps=4),
        [ChatMessage(role="user", content="今天天气怎么样")],
        trace=trace,
    )

    assert len(fake.calls) == 3
    assert any(
        n["node"] == "guard" and n["input"].get("reason") == "place" for n in trace.nodes
    )
    # 纠正提示必须真的进了下一轮 prompt，且不能点名被作废的地名
    nudge = "".join(m.content for m in fake.calls[2][0] if m.role == "system")
    assert "地名用户从没说过" in nudge
    assert "湛江" not in nudge
    assert events[-1].reason == "stop"
