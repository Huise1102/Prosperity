"""P1：历史压缩（OpenHands LLMSummarizingCondenser 的简化版）。

只压缩跨轮持久化的「用户/助手文本」；单轮内的工具输出由 context.py 的工具结果清理处理。

滑动窗口两道触发条件，满足其一即压缩：
1. 估算 token 超过可用预算的 50%；
2. 用户轮数达到 TRIGGER_TURNS（且历史本身够大，否则摘要调用比省下的还贵）。
压缩时保留最近 3 轮，其余压成结构化摘要；首次压缩会把用户最初的请求原文
作为锚点带进摘要，避免长任务里「最初的目标/约束」被一轮轮摘要稀释掉。
任何失败都退回原历史，不影响本轮回答。
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..core.config import ModelConfig
from ..core.events import TextDelta
from ..core.types import ChatMessage, ChatOptions
from ..providers import get_provider
from .context import TOOL_OVERHEAD, estimate_tokens

KEEP_RECENT = 6          # 保留最近 3 轮（user + assistant）
TRIGGER_RATIO = 0.5      # 超过可用预算的一半就压缩
TRIGGER_TURNS = 12       # 或用户轮数达到 12（滑动窗口兜底，防止短轮次无限堆积）
TRIGGER_MIN_TOKENS = 2000  # 太小的历史压了不划算：摘要本身要花一次完整调用
ANCHOR_CHARS = 200       # 最初请求原文的保留长度
MAX_TRANSCRIPT = 20000   # 送给摘要模型的字符上限
SUMMARY_TIMEOUT = 90.0

SUMMARY_SYSTEM = (
    "你是对话压缩器。把给定的助手对话历史压缩成一段中文结构化摘要，"
    "只保留继续工作必需的信息，不要客套话，不要编造。"
)

SUMMARY_TEMPLATE = """已有摘要（可能为空）：
{previous}

用户最初请求的原文（首次压缩时用它锚定目标与约束，不得丢弃；已有摘要时为（无））：
{anchor}

需要合并进摘要的历史对话：
{transcript}

请输出更新后的摘要，控制在 400 字以内，按以下四部分组织：
1. 用户目标与约束（沿用最初请求里的约束，不要弱化）；
2. 已完成的操作与结论（保留文件路径、行号、命令、关键参数）；
3. 未完成事项与下一步；
4. 关键错误与失败原因（如果之后解决了，注明已解决）。"""


def usable_budget(cfg: ModelConfig) -> int:
    """与 context.trim 使用同一套预算口径。"""
    return max(int(cfg.context_window * 0.9) - cfg.max_tokens - TOOL_OVERHEAD, 512)


def history_tokens(history: list[dict[str, Any]]) -> int:
    return sum(estimate_tokens(m.get("content") or "") + 8 for m in history)


def user_turns(history: list[dict[str, Any]]) -> int:
    return sum(1 for m in history if m.get("role") == "user")


def _first_user_text(history: list[dict[str, Any]]) -> str:
    """用户最初的请求：作为摘要锚点，长任务里最容易被稀释掉的就是它。"""
    for m in history:
        if m.get("role") == "user":
            return (m.get("content") or "").strip()[:ANCHOR_CHARS]
    return ""


async def maybe_compact(
    cfg: ModelConfig,
    history: list[dict[str, Any]],
    *,
    previous: str = "",
) -> tuple[list[dict[str, Any]], str, int | None]:
    """返回 (保留的历史, 摘要, 新摘要覆盖到的消息 id 或 None)。

    没触发或不满足条件时返回原历史与空 upto，调用方不需要落库。
    """
    if len(history) <= KEEP_RECENT:
        return history, previous, None
    tokens = history_tokens(history)
    over_budget = tokens >= usable_budget(cfg) * TRIGGER_RATIO
    # 轮数滑窗：短轮次的长会话 token 涨得慢，但每轮仍要重发全部历史，
    # 所以按轮数兜一道；太小的历史不压，摘要调用的成本会超过收益。
    over_turns = user_turns(history) >= TRIGGER_TURNS and tokens >= TRIGGER_MIN_TOKENS
    if not (over_budget or over_turns):
        return history, previous, None

    older, recent = history[:-KEEP_RECENT], history[-KEEP_RECENT:]
    if not older:
        return history, previous, None

    lines: list[str] = []
    for m in older:
        content = (m.get("content") or "").strip()
        if content:
            lines.append(f"{m.get('role')}: {content}")
    transcript = "\n\n".join(lines)
    if not transcript:
        return history, previous, None
    # 摘要请求本身也要放得进模型窗口：按可用预算的 60% 截断，避免小上下文模型直接 400
    limit = min(MAX_TRANSCRIPT, max(2000, int(usable_budget(cfg) * 0.6)))
    if len(transcript) > limit:
        transcript = transcript[-limit:]

    # 首次压缩才带锚点：之后的目标与约束已经写进 previous 里了
    anchor = "" if previous else _first_user_text(history)
    prompt = SUMMARY_TEMPLATE.format(
        previous=previous or "（无）",
        anchor=anchor or "（无）",
        transcript=transcript,
    )
    summary = await _summarize(cfg, prompt)
    if not summary:
        return history, previous, None

    upto = int(older[-1].get("id") or 0)
    return recent, summary, (upto or None)


async def _summarize(cfg: ModelConfig, prompt: str) -> str:
    opts = ChatOptions(
        temperature=0.2,
        max_tokens=600,
        thinking=False,
        context_window=cfg.context_window,
        extra_body=dict(cfg.extra_body),
    )
    provider = get_provider(cfg)
    msgs = [
        ChatMessage(role="system", content=SUMMARY_SYSTEM),
        ChatMessage(role="user", content=prompt),
    ]
    parts: list[str] = []

    async def collect() -> str:
        async for ev in provider.chat_stream(msgs, opts):
            if isinstance(ev, TextDelta):
                parts.append(ev.text)
        return "".join(parts).strip()

    try:
        return await asyncio.wait_for(collect(), timeout=SUMMARY_TIMEOUT)
    except Exception:
        return ""
