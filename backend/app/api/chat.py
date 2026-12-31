"""聊天主端点：POST /api/chat → SSE 事件流。"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agent import approvals, compact, mentions, preferences, skills, tools
from ..agent.context import messages_tokens
from ..agent.loop import (
    EDIT_INTENT_WORDS,
    REALTIME_WORDS,
    asks_clarification,
    run_turn,
)
from ..agent.trace import Trace, clip
from ..core.config import ConfigError, load_settings
from ..core.events import (
    SSE_HEADERS,
    End,
    ErrorEvent,
    Event,
    PING,
    PlanEvent,
    ReasoningDelta,
    Start,
    TextDelta,
    TextReset,
    ToolCall,
    ToolResult,
    TraceEvent,
    Usage,
    encode,
)
from ..core.types import ChatMessage
from ..store.db import get_store

router = APIRouter()

# run_id → 取消信号（前端断开连接也会取消，这里只是显式兜底）
_cancels: dict[str, asyncio.Event] = {}

MD_PATH_RE = re.compile(r"[\w\u4e00-\u9fff./\\-]+\.md\b")
SIZE_WORDS = ("字号", "字体", "字体大小", "加大", "放大", "缩小", "改小", "改大")
MD_SIZE_NOTICE = (
    "【Markdown 能力约束】目标文件是 Markdown（.md），它没有字号、字体、颜色属性。\n"
    "用户说「标题加大一个字号」时，唯一等价操作是提升标题层级（## → #）；「缩小」则相反。\n"
    "如果标题已经是 #，不能再放大，应直接说明并建议加粗或调整层级结构。\n"
    "严禁把 # 改成 ## 当作「加大」——那是变小；也不要用文字说明代替真实改动。"
)


def _markdown_size_notice(text: str, history: list[dict]) -> str:
    """当前消息在调字号、且最近上下文出现过 .md 文件时，注入 Markdown 能力约束。"""
    if not any(w in text for w in SIZE_WORDS):
        return ""
    recent = [text] + [m.get("content") or "" for m in history[-6:]]
    return MD_SIZE_NOTICE if any(MD_PATH_RE.search(t) for t in recent) else ""


# 追问句之后，用户只补了个参数（「苏州」「明天」）时，弱模型会再问一遍
# 「请提供具体的天气需求」——它没有把短补充接回上一轮的问题。
_FOLLOWUP_MAX = 12
_QUESTION_WORDS = ("怎么样", "如何", "多少", "什么", "为什么", "几点", "吗", "?", "？")


def _followup_merge(text: str, history: list[dict]) -> str:
    """上一轮在追问、这一轮只补了个短参数 → 返回补全后的完整问题，否则返回空串。

    只提示「这是补参数」不够：实测弱模型会把「苏州」当成新问题，回一段城市介绍。
    所以这里直接把上一轮的 user 原文和这句拼成完整问题，作为本轮真正的用户输入。
    """
    text = text.strip()
    if not text or len(text) > _FOLLOWUP_MAX:
        return ""
    if any(w in text for w in _QUESTION_WORDS):
        return ""
    last = ""
    merged = ""
    for msg in reversed(history):
        if msg["role"] == "assistant" and not last:
            last = msg["content"] or ""
        elif msg["role"] == "user" and last:
            merged = f"{msg['content']} {text}".strip()
            break
    if not last or not merged or not asks_clarification(last):
        return ""
    return merged


def _followup_notice(text: str, merged: str) -> str:
    """配合 `_followup_merge`：说明这轮的用户输入已被补全，别再解释或反问。"""
    return (
        "【承接提示】用户上一句只补充了参数，本轮输入已与上一轮的问题合并："
        f"「{clip(merged, 160)}」（用户原话：「{clip(text, 40)}」）。\n"
        "直接回答这个合并后的问题，缺时效信息就 search；"
        "不要解释这个词本身，不要再要求补充信息，也不要反问。"
    )


def _now_notice() -> str:
    """真实时间：模型训练数据里的日期会过期，不注入就会编出几年前的「今天」。"""
    now = datetime.now()
    week = "一二三四五六日"[now.weekday()]
    return (
        f"【当前时间】{now:%Y-%m-%d} {now:%H:%M}（星期{week}，Asia/Shanghai）。\n"
        "涉及「今天 / 现在 / 最新」时以此为准，不要使用训练数据里的日期；"
        "需要精确到秒再用 now 工具。"
    )


class ChatRequest(BaseModel):
    input: str = Field(min_length=1, max_length=20000)
    session_id: str | None = None
    model_id: str | None = None
    # 权限来自设置页（localStorage），随请求带上来；后端据此决定暴露哪些工具
    permission: Literal["readonly", "workspace", "full"] = "workspace"
    # 设置页「技能」里勾选的技能 id；无效 id 忽略，内容由后端从文件读取
    skills: list[str] = Field(default_factory=list)


@router.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    settings = load_settings()
    try:
        cfg = settings.get(req.model_id or settings.default_model_id)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = get_store()
    session_id = req.session_id
    if not session_id or store.get_session(session_id) is None:
        session_id = store.create_session(req.input[:40], cfg.id)["id"]
    else:
        store.touch_session(session_id)

    history = store.messages(session_id)
    # 上一轮留下的任务清单：在压缩过滤之前取，免得摘要把清单一起吃掉
    last_plan = next((m["plan"] for m in reversed(history) if m.get("plan")), None)
    store.add_message(session_id, "user", req.input, model_id=cfg.id)

    # P1：已有摘要时只回放摘要之后的消息；接近预算时把更早的历史压成摘要并落库。
    # 失败时 maybe_compact 会原样返回，本轮照常进行（trim 仍会兜底）。
    saved = store.get_summary(session_id)
    summary_text = saved["content"] if saved else ""
    if saved:
        history = [m for m in history if m["id"] > saved["upto_id"]]
    history, summary_text, new_upto = await compact.maybe_compact(
        cfg, history, previous=summary_text
    )
    if new_upto:
        try:
            store.save_summary(session_id, new_upto, summary_text)
        except Exception:
            pass

    # @ 引用：把文件内容作为一条 system 注入，只影响本次请求（不落库）
    context_block, context_files = mentions.build(req.input)

    messages: list[ChatMessage] = []
    if cfg.system_prompt:
        messages.append(ChatMessage(role="system", content=cfg.system_prompt))
    # 偏好：AGENTS.md（项目规则）+ data/harness.md（用户偏好），每轮都注入。
    # ReAct 各步复用同一份 messages，所以模型调用工具前也能读到这两份约定。
    pref_block, pref_sources = preferences.build()
    if pref_block:
        messages.append(ChatMessage(role="system", content=pref_block))
    # 没开工具的模型也要能在 Trace 里看到这一步，所以先占位
    md_notice = ""
    # 开了工具的模型，注入「联网核实」铁律：实时信息必须查、追问也要重新核实，
    # 避免模型用训练记忆或上轮旧结论编造（尤其天气/新闻/股价这类时效性内容）。
    if cfg.tools:
        # 澄清铁律放最前：实测弱模型遇到「天气怎么样」这类缺参数的问题，会直接 search，
        # 然后把搜索引擎按 IP 定位的默认城市当成用户所在地，给出一个用户没问过的城市的数据。
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【澄清铁律】缺必要信息就先问，不要让工具替你猜：\n"
                    "1. 问天气/气温却没给地点 → 先问城市或地区，禁止调用 search / fetch；"
                    "更不许把检索结果里的默认城市当成用户所在地。\n"
                    "2. 用户消息里已经出现地名（哪怕只是简称，如「宿迁」「赤坎」）就算给了地点，"
                    "直接查，不要再反问。\n"
                    "3. 「给我结果」「那个文件」这类指代不明，先问清指哪一个。"
                ),
            )
        )
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【联网铁律】天气、新闻、股价、最新数据等时效信息，必须 search 后再 fetch "
                    "读正文，禁止凭记忆或猜测编造；追问时关键参数变了就重新核实，"
                    "数据要和用户问的城市、时间严格对齐；"
                    "缺地点时先按澄清铁律追问，拿到地点再查；"
                    "多任务并行先接最近一个未完成的任务，「给我结果」这类指代不明先反问。"
                ),
            )
        )
        # 改动契约：只做被要求的修改、保留未授权属性、执行后验证。
        # 这段不是「建议」，是判定失败的硬条件（对应实测里 +0 −0 却宣称已完成的案例）。
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【改动铁律】违反任一条都算失败：\n"
                    "1. 只改用户点名的属性，没点名的一律不动。\n"
                    "2. 改前必须 read_file 取当前内容；不许凭记忆或自己的总结匹配 old，"
                    "匹配不上就重读。\n"
                    "3. 工具返回「+0 −0」「内容一致」「找不到这段文本」= 这次没改成，"
                    "禁止说已完成，换做法或如实说明。\n"
                    "4. 文件格式表达不了该属性（.md 没有字号/字体/颜色）时，先说明并给 1-2 个"
                    "可选项，不许用近似改动顶替。\n"
                    "5. 改完读「校验：…」行确认目标属性变了；出现「有标题不再是标题」= 改坏了，"
                    "必须改回（标题加粗写 `# **标题**`，`#` 留在行首）。\n"
                    "6. 不许用「请稍等」这类没有工具调用的空承诺结束一轮。\n"
                    "7. 纯文字改写任务不调文件工具，也不要先重复原文，只输出结果。"
                ),
            )
        )
        md_notice = _markdown_size_notice(req.input, history)
        if md_notice:
            messages.append(ChatMessage(role="system", content=md_notice))
        # 「写一个程序」不是聊天题：产出物必须落在工作区里，否则没法运行、没法改。
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【产出物落盘】用户要「写一个程序 / 脚本 / 游戏 / 页面 / 工具」时：\n"
                    "1. 用 write_file 把完整代码写进工作区（自己取合适的文件名），"
                    "不能只在回复里贴代码——那样用户既跑不了也改不了。\n"
                    "2. 用户说「运行」：必须真的接一次 run_shell 执行 `python 文件名`，"
                    "只回一句「运行命令如下…」等于没运行；禁止把整段代码塞进 `python -c`"
                    "（超过 2000 字符会直接失败）。\n"
                    "3. 有窗口的程序（turtle / pygame）会占住前台、30 秒后被终止，"
                    "这时如实说明结果，并告诉用户在本机终端运行 `python 文件名`。\n"
                    "4. 落盘后不必再把整份代码贴进回复（文件里能看、界面也能展开），"
                    "只给文件路径 + 运行结果/命令；需要依赖就说明安装方式。"
                ),
            )
        )
    # 用户纠正你时别再复读上一轮结论：实测用户说「没有，运行成功了我自己关掉了」，
    # 模型又解释一遍「Tkinter 环境有问题」，完全没听。
    messages.append(
        ChatMessage(
            role="system",
            content=(
                "【纠正铁律】用户说「没有 / 不是 / 我说的是 / 我刚才说过」时，表示你理解错了：\n"
                "1. 以他的最新说法为准，不要重复上一轮的结论、诊断和建议；\n"
                "2. 他若只说了半句（如「但是有个问题」），先问清问题是什么，不要替他脑补；\n"
                "3. 报错信息要与他的描述对齐：他说「运行成功了、窗口是我关的」，"
                "那后面的报错就是关窗引起的，不是环境坏了。"
            ),
        )
    )
    if summary_text:
        messages.append(            ChatMessage(
                role="system",
                content=(
                    "【更早对话的压缩摘要（原文已省略）】\n" + summary_text +
                    "\n摘要可能不完整，涉及文件内容或具体改动时仍要 read_file 核实。"
                ),
            )
        )
    if last_plan:
        messages.append(
            ChatMessage(
                role="system",
                content=(
                    "【任务清单（上一轮留下的）】\n"
                    + tools.render_plan(list(last_plan))
                    + "\n没完成就接着推进：完成一项立刻用 todo_write 更新状态；"
                    "用户换了目标就重写清单，别沿用旧目标。"
                ),
            )
        )
    for m in history:
        messages.append(ChatMessage(role=m["role"], content=m["content"]))
    # 工具轨迹回放：历史里只有 user/assistant 文本，模型跨轮次会「记得自己改过」
    # 却拿不出任何证据。注回最近几条工具摘要，让「已做过什么」在下一轮可见。
    if cfg.tools:
        logs = store.tool_logs(session_id, 5)
        if logs:
            # 回放只是让模型知道「做过什么」，不进原文：它跟着每一轮重发，越短越好
            lines = [
                f"- {lg['name']}({clip(lg['args'], 120)}) → "
                f"{'ok' if lg['ok'] else '失败'}：{clip(lg['result'], 120)}"
                for lg in logs
            ]
            messages.append(
                ChatMessage(
                    role="system",
                    content=(
                        "【本会话近期工具记录（只是摘要，不代表文件此刻的状态）】\n"
                        + "\n".join(lines)
                        + "\n要改文件前仍必须 read_file 确认当前内容；这里写着「已修改」"
                        "也不能替代写后校验。"
                    ),
                )
            )
    # 技能：设置页勾选的长期指令，只影响本次请求（与 @ 引用一样不落库）。
    # 有工具时只下发「id + 描述」菜单，正文由 load_skill 按需拉取；
    # 没开工具的模型没法自己加载，退回整份注入保底。
    skill_on_demand = bool(cfg.tools and req.skills)
    skill_block = (
        skills.menu(req.skills) if skill_on_demand else skills.build_block(req.skills)
    )
    if skill_block:
        messages.append(ChatMessage(role="system", content=skill_block))
    if context_block:
        messages.append(ChatMessage(role="system", content=context_block))
    # 这两段贴着用户输入放：内容是每轮都会变的（时间精确到分、承接提示依赖上一轮），
    # 放到前面会把它们之后的整段前缀缓存全部打掉。
    merged = _followup_merge(req.input, history)
    user_text = req.input
    if merged:
        # 短补充（「苏州」）被补成完整问题后送给模型；落库与前端显示的仍是用户原话
        messages.append(ChatMessage(role="system", content=_followup_notice(req.input, merged)))
        user_text = merged
    messages.append(ChatMessage(role="system", content=_now_notice()))
    messages.append(ChatMessage(role="user", content=user_text))

    run_id = f"r_{uuid.uuid4().hex[:10]}"
    cancel = asyncio.Event()
    _cancels[run_id] = cancel

    # 执行轨迹：先记下本轮上下文装配的结果，后续由 loop 往同一个对象里追加节点
    trace = Trace(run_id=run_id, session_id=session_id, message=req.input, model=cfg.model)
    # 一次请求的真实链路拆成独立节点：会话准备 → 上下文装配 → 意图判定 →（模型/工具轮）→ 收尾。
    # 拆细不是凑步数，每一步都对应下面真实的代码动作，出问题时能直接定位到哪一步。
    trace.add(
        "session",
        input={"session_id": session_id, "model": cfg.id, "permission": req.permission},
        output={
            "history": len(history),
            "summary": bool(summary_text),
            "compacted": bool(new_upto),
            "plan": len(last_plan or []),
        },
    )
    trace.add(
        "context",
        input={
            "history": len(history),
            "summary": bool(summary_text),
            "compacted": bool(new_upto),
            "preferences": [p["path"] for p in pref_sources],
            "skill_ids": req.skills,
            "skill_mode": "on_demand" if skill_on_demand else ("inline" if req.skills else "none"),
            "mentions": context_files,
        },
        output={
            "messages": len(messages),
            "system_chars": sum(len(m.content) for m in messages if m.role == "system"),
            "tokens": messages_tokens(messages),
        },
    )
    trace.add(
        "intent",
        input={"text": clip(req.input, 80)},
        output={
            "realtime": any(w in req.input for w in REALTIME_WORDS),
            "edit": any(w in req.input for w in EDIT_INTENT_WORDS),
            "followup": bool(merged),
            "md_notice": bool(md_notice),
            "skills": req.skills,
        },
    )

    async def generator():
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage = Usage()
        finish = "stop"
        error_text = ""
        session_out = session_id
        pending_calls: dict[str, tuple[str, str]] = {}
        trace_data: dict | None = None
        # 清单默认沿用上一轮的：这一轮没动清单，也要把状态继续存给下一轮
        plan_out: list[dict[str, str]] = list(last_plan or [])

        yield encode(Start(run_id=run_id, model_id=cfg.id, model=cfg.model))
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def emit(ev: Event) -> None:
            """旁路事件（审批请求）：泵在被工具阻塞时也能立刻把事件推到客户端。"""
            await queue.put(ev)

        async def pump() -> None:
            try:
                async for item in run_turn(
                    cfg,
                    messages,
                    session_id=session_out,
                    run_id=run_id,
                    permission=req.permission,
                    emit=emit,
                    trace=trace,
                    skills=req.skills,
                ):
                    await queue.put(item)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 兜底：任何异常都翻成事件，不污染 SSE 连接
                await queue.put(ErrorEvent(code="internal", message="内部错误", detail=repr(exc)))
            finally:
                await queue.put(None)

        task = asyncio.create_task(pump())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # 没有新事件时也要尊重取消：审批挂起时不会有任何事件
                    if cancel.is_set():
                        finish = "aborted"
                        yield encode(End(reason="aborted"))
                        break
                    yield PING
                    continue

                if event is None:
                    break

                if cancel.is_set():
                    finish = "aborted"
                    yield encode(End(reason="aborted"))
                    break

                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                elif isinstance(event, TextReset):
                    text_parts.clear()      # 守卫触发重答：已流出的旧文本不算最终结果
                elif isinstance(event, ReasoningDelta):
                    reasoning_parts.append(event.text)
                elif isinstance(event, Usage):
                    usage = event
                elif isinstance(event, ToolCall):
                    pending_calls[event.id] = (event.name, event.args or "")
                elif isinstance(event, ToolResult):
                    name, args = pending_calls.pop(event.id, ("?", ""))
                    try:
                        store.add_tool_log(
                            session_out, run_id, name, args, event.content or "", event.ok
                        )
                    except Exception:
                        pass          # 记轨迹失败不能影响这次回答
                elif isinstance(event, PlanEvent):
                    plan_out = event.items
                elif isinstance(event, End):
                    finish = event.reason
                elif isinstance(event, ErrorEvent):
                    finish = "error"
                    error_text = f"{event.message} {event.detail}".strip()

                if isinstance(event, (End, ErrorEvent)):
                    # 轨迹紧贴结束事件发：节点已记完，前端先存档再收尾
                    trace_data = trace.snapshot(
                        finish=event.reason if isinstance(event, End) else "error",
                        elapsed_ms=event.elapsed_ms if isinstance(event, End) else 0,
                        usage=usage,
                    )
                    yield encode(TraceEvent(trace=trace_data))
                    yield encode(event)
                    break
                yield encode(event)
        finally:
            task.cancel()
            approvals.cancel_run(run_id)      # 挂起的审批按拒绝收掉，别让协程悬着
            _cancels.pop(run_id, None)
            # 落库用同步 sqlite，很快；客户端中途断开也要把已有内容存下来
            try:
                text = "".join(text_parts)
                reasoning = "".join(reasoning_parts)
                # 中途断开时没有结束事件，也就没有快照：这里补一份，历史里仍能看轨迹
                snapshot = trace_data or trace.snapshot(
                    finish=finish, usage=usage
                )
                if text or reasoning:
                    store.add_message(
                        session_out, "assistant", text, reasoning, cfg.id,
                        trace=json.dumps(snapshot, ensure_ascii=False),
                        plan=json.dumps(plan_out, ensure_ascii=False) if plan_out else "",
                    )
                store.add_run(
                    session_out,
                    cfg.id,
                    usage.ttft_ms,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    finish,
                    error_text,
                )
            except Exception:
                pass

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            **SSE_HEADERS,
            "X-Run-Id": run_id,
            "X-Session-Id": session_id,
            # 这次实际注入了哪些文件（ASCII 安全，前端以后要展示也能直接用）
            "X-Context-Files": json.dumps(context_files) if context_files else "[]",
            # 本轮注入的偏好文件：路径 + 字符数，供前端展示「为什么模型照/没照做」
            "X-Preference-Files": json.dumps(pref_sources, ensure_ascii=True),
        },
    )


@router.post("/chat/{run_id}/cancel")
async def cancel(run_id: str) -> dict:
    event = _cancels.get(run_id)
    if not event:
        return {"ok": False, "detail": "run 不存在或已结束"}
    event.set()
    return {"ok": True}


@router.get("/runs")
async def runs(limit: int = 50) -> dict:
    return {"runs": get_store().recent_runs(limit)}
