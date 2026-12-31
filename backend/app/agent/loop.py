"""Agent 循环：M3 = ReAct 最小闭环。

一次用户输入 → 最多 max_steps 次上游请求。模型每轮要么直接回答（没有 tool_calls），
要么给出若干 tool_calls；后者被执行、结果回填成 tool 消息，再请求一轮。

边界约定（上层 API 与前端事件协议都不变）：
- `usage` 跨步累加，只在最后发一次（前端一条消息只显示一次用量）；
- `end` 也只在最后发一次，步数用尽时 reason = `tool_limit`；
- 任何一步出错就停下并结束，不带着残缺历史继续请求。
- 写工具跑完会补一条 `change` 事件（diff 摘要），前端据此在卡片上挂「+N −M」。
"""

from __future__ import annotations

import asyncio
import difflib
import re
import time
from typing import AsyncIterator, Awaitable, Callable

from ..core.config import ModelConfig
from ..core.events import (
    Change,
    End,
    ErrorEvent,
    Event,
    PlanEvent,
    TextDelta,
    TextReset,
    ToolCall,
    ToolResult,
    Usage,
)
from ..core.types import ChatMessage, ChatOptions
from ..providers import get_provider
from . import checks, tools
from .context import messages_tokens, trim
from .trace import ARGS_CLIP, RESULT_CLIP, Trace, clip, since, stopwatch


EDIT_INTENT_WORDS = (
    "改", "修", "替换", "加粗", "去掉", "删除", "放大", "缩小", "调大", "调小",
    "改大", "改小", "重命名", "补上", "加上", "插入", "换成", "统一", "格式化",
)
REALTIME_WORDS = (
    "天气", "气温", "温度", "下雨", "下雪", "降雨", "空气质量",
    "股价", "汇率", "实时", "新闻", "考试时间", "报名时间", "分数线",
)
# 实时信息只 search 不 fetch，模型就只能拿到标题和链接，最后必然给链接或编数字。
# 这道闸在整轮结束时兜一次：没有成功抓过正文，就强制再跑一轮。
WEATHER_NUDGE = (
    "【系统检查】用户问的是实时信息（天气/新闻/股价等），但这一轮没有成功调用 fetch "
    "获取网页正文，你的回答没有可验证来源。\n"
    "现在必须这么做：\n"
    "1) 用 search 找到权威来源；\n"
    "2) 用 fetch 打开至少一个结果页，拿到正文里的具体数据；\n"
    "3) 只依据正文回答。\n"
    "如果 fetch 失败或正文没有数据，就直接说明「无法获取实时数据」，"
    "禁止给温度、湿度、价格等具体数字，也不要用链接列表代替回答。"
)
# 用户重复追问时，模型经常原样重复上一轮答案。重复一次就要求换策略，
# 避免四轮都是同一份链接。
REPEAT_NUDGE = (
    "【系统检查】你这次的回答与上一轮几乎相同，用户重复提问说明问题没有被解决。\n"
    "不要重复原答案：换检索词、换工具（search → fetch）、"
    "或明确说明你拿不到数据的原因和限制。"
)
# 数字取证：实测里模型会一边引用抓到的「晴 / -6～4℃」，一边编出「3℃ / 湿度 85%」，
# 后者在正文里根本不存在。这里只约束「有没有依据」，不改写内容。
DIGIT_NUDGE = (
    "【系统检查】你回答里的这些数字在本轮工具返回的正文里找不到：{nums}。\n"
    "数字必须有依据：要么换成正文里真实出现的数值（注意单位与城市要对上），"
    "要么删掉这些数字并说明「无法获取」。禁止编造温度、湿度、百分比、价格等具体数据。"
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")

# 一批只读调用最多并发这么多：再多收益有限，反而把后端连接和工具超时压满
PARALLEL_MAX = 4
# 同一工具调用（name + 参数完全相同）最多真正执行这么多次，超过就不再执行。
# 实测弱模型会因为工具结果被上下文清理抹掉而原地重试，能空转几十轮。
REPEAT_TOOL_MAX = 3
# 会改盘、要审批、或改共享状态（清单）的工具不能并发，必须逐条串行
_SERIAL_TOOLS = {"todo_write", "load_skill"} | tools.WRITE_TOOLS


def _parallel_safe(name: str) -> bool:
    """只读工具可以并发；写工具、MCP 工具（需要逐次审批）与清单/技能读取走串行。"""
    return name not in _SERIAL_TOOLS and not name.startswith(tools.MCP_PREFIX)


async def _run_tool(
    cid: str,
    tc: ToolCall,
    cache: dict[str, tuple[bool, str]],
    repeats: dict[str, int],
) -> tuple[bool, str, int]:
    """执行单条工具：绑定 call id、按「name+参数」去重，返回 (ok, 输出, 耗时 ms)。

    只读工具重复调用直接复用上次结果——结果常被上下文清理抹掉，模型会以为没执行而原地重试。
    写工具与 MCP 工具不去重（副作用不可假设幂等），仍逐条真跑。
    """
    key = f"{tc.name}\x00{tc.args or ''}"
    repeats[key] = repeats.get(key, 0) + 1
    reusable = tc.name not in tools.WRITE_TOOLS and not tc.name.startswith(tools.MCP_PREFIX)
    if reusable and key in cache:
        if repeats[key] > REPEAT_TOOL_MAX:
            return False, (
                f"同一调用已重复 {repeats[key]} 次，已停止执行："
                "换参数，或直接依据已有结果回答。"
            ), 0
        ok, out = cache[key]
        return ok, f"（相同调用已执行过，直接复用上次结果，不要重复调用）\n{out}", 0

    tools.set_call(cid)
    at = stopwatch()
    ok, out = await tools.call(tc.name, tc.args)
    if reusable:
        cache[key] = (ok, out)
    return ok, out, since(at)


def _unsupported_numbers(said: str, evidence: str) -> list[str]:
    """回答里出现、但本轮工具输出里找不到的数字（只挑两位数以上，避免误伤序号）。"""
    if not evidence:
        return []
    known = set(_NUM_RE.findall(evidence))
    missing = {n for n in _NUM_RE.findall(said) if n not in known and len(n) >= 2}
    return sorted(missing)


# 实体取证：实测里用户只说「今天天气怎么样」，模型就把搜索结果的默认城市（IP 定位）
# 当成了用户所在地，数字全对、对象全错——数字闸管不到这种错误，只能单独拦地名。
PLACE_NUDGE = (
    "【系统检查】你上一版回答里的地名用户从没说过，它们来自检索结果里的默认城市"
    "（按用户 IP 定位），不能当成用户的所在地。\n"
    "现在重新回答：先说明你无法确定用户所在城市，请用户给出城市或地区；"
    "在拿到地点之前，不要给任何具体城市名、气温、湿度、价格。\n"
    "注意：不要复述、不要引用、也不要解释你被作废的那一版内容——"
    "用户没说过任何地点，回答里出现具体地名只会让用户困惑。"
)
# 地名后缀粗筛：正文里「XX市 / XX区 / XX县」很常见，够用且不引额外依赖
_PLACE_RE = re.compile(r"([\u4e00-\u9fa5]{2,6})(?:市|区|县|镇|州)")
# 直接跑正则会把前后虚词黏进地名（「当前苏州的天气」→「当前苏」、
# 「信息来自苏州天气预报」→「于天气网的苏」），所以先按虚词切片段再匹配。
_PLACE_SPLIT_RE = re.compile(
    r"[的了在于是为、，。；：！？\s（）()\[\]「」“”\"'—…]"
    r"|来自|以上|根据|来源|当前|目前|现在|今天|明天|昨天|前天"
)
# 行政区划泛称，命中它们不代表「编造了用户没说的地点」
_GENERIC_PLACES = {
    "市区", "城区", "地区", "辖区", "小区", "园区", "景区", "社区",
    "开发区", "自治区", "地级市", "县级市", "全市", "全省", "全国",
}
# 「个城市 / 哪个市 / 该地区」这类指代词也会命中后缀，但不是地名
_NON_PLACE_HEADS = "个哪该这那本各某全"
# 残留的前导词（片段切分之后仍可能出现）
_PLACE_NOISE_HEADS = ("今天", "明天", "昨天", "前天", "目前", "现在", "当地", "该地")


def _last_user_text(history: list[ChatMessage]) -> str:
    for msg in reversed(history):
        if msg.role == "user":
            return msg.content
    return ""


def _unsupported_places(said: str, user_text: str) -> list[str]:
    """回答里出现、用户却从没提过的地名。

    只按行政区划后缀做粗筛，并且「用户已经给过地点」时整体放行：
    回答里只要有一处地名与用户的话对得上，就不属于「凭空假设所在地」。
    """
    if not said or not user_text:
        return []
    segments = [s for s in _PLACE_SPLIT_RE.split(said) if s]
    names = [n.strip() for seg in segments for n in _PLACE_RE.findall(seg)]
    cleaned: list[str] = []
    for name in names:
        for noise in _PLACE_NOISE_HEADS:
            if name.startswith(noise):
                name = name[len(noise):]
        # 泛称按「包含」判：「城市或地区」这种被正则整块吃进来的也要放过
        if (
            len(name) >= 2
            and name[0] not in _NON_PLACE_HEADS
            and not any(g in name for g in _GENERIC_PLACES)
        ):
            cleaned.append(name)
    names = cleaned
    if not names:
        return []
    if any(n in user_text or n[:2] in user_text for n in names):
        return []
    return list(dict.fromkeys(names))


# 弱模型最常见的失败不是改错，而是「只把结果写在回复里，文件一个字节没动」。
# 这道闸在整轮结束时兜一次：有改动意图但没有任何写工具成功 → 追加一轮强制纠正。
EDIT_NUDGE = (
    "【系统检查】这一轮用户要求的是改动文件，但你从头到尾没有成功执行任何写工具"
    "（write_file / edit_file），文件没有被修改。只在回复里贴「修改后的内容」不算完成。\n"
    "现在必须这么做：\n"
    "1) 先用 read_file 读出目标文件的当前内容（不要凭记忆或凭之前注入的片段）；\n"
    "2) 用 edit_file 真正落盘（old 必须与原文逐字符一致、且唯一命中）；\n"
    "3) 读工具返回的「校验：…」行，确认目标属性真的变了再说完成。\n"
    "如果这个改动在文件格式里表达不了，就直接说明「表达不了」并给出可选方案，"
    "不许再输出一段假称已修改的文本。"
)


# 诊断回灌：改完文件不等于改对。仓库声明了检查命令（.harness/checks.json）时，
# 写盘后自动跑一遍，失败就把错误摘要交回去，逼模型在收尾前自己修掉。
CHECK_NUDGE = (
    "【系统检查】你刚改动的文件没有通过仓库的自动检查，输出摘要如下：\n"
    "```\n{digest}\n```\n"
    "不要解释检查本身，先按报错修：用 read_file 看清相关代码，再用 edit_file 改到检查通过。"
    "如果确认这条错误与你本次改动无关（本来就有），说明依据后停止。"
)


# 重复工具调用闸：同一调用（name + 参数）连续出现，说明模型在空转，
# 结果多半被上下文清理抹掉后它以为没执行。这里直接把清单/结果复用并提示它别再调。
REPEAT_TOOL_NUDGE = (
    "【系统检查】你把同一个工具调用重复执行了多次（参数完全相同）。"
    "它的结果已经在上下文里，不要再调用；换参数，或直接依据已有结果回答。"
)
# 新建产出物的落盘闸：实测「写一个贪吃蛇游戏」模型只在回复里贴 3840 字代码，
# 工作区里一个文件都没建；用户说「运行」时又把整段代码塞进 run_shell -c，超长直接失败。
CREATE_INTENT_WORDS = (
    "写一个", "写个", "做一个", "做个", "生成一个", "生成个", "帮我写", "帮我做",
    "实现一个", "实现个", "开发一个", "开发个", "搭一个", "搭个", "创建一个", "创建个",
)
CREATE_NOUNS = (
    "程序", "脚本", "游戏", "页面", "网页", "工具", "应用", "demo", "示例", "网站", "小程序",
)
CREATE_NUDGE = (
    "【系统检查】用户要你新建一个可运行的东西（程序/脚本/游戏/页面），"
    "但你这一轮只在回复里贴了代码，工作区里没有创建任何文件——这不算完成。\n"
    "现在必须这么做：\n"
    "1) 用 write_file 把完整代码写进工作区，文件自己取个合适的名字（如 snake.py）；\n"
    "2) 再告诉用户文件路径和怎么运行。\n"
    "用户还说了「运行」的话，写完接着用 run_shell 执行 `python 文件名`；"
    "禁止把整段代码塞进 `python -c`——超过 2000 字符会直接失败。"
)
# run_shell 因为命令太长被拒：正确做法是先落盘再执行，不是让用户自己存文件
OVERSIZE_NUDGE = (
    "【系统检查】你刚才那条 run_shell 因为命令过长（超过 2000 字符）没执行。\n"
    "不要改成「让用户自己保存再运行」，也不要把代码截短重试：\n"
    "先用 write_file 把完整代码写成文件，再用 run_shell 执行 `python 文件名`。"
)
# 图形程序被用户关掉窗口后的收尾报错：这是正常退出痕迹，不是环境坏了。
# 实测模型把它当「Tkinter 没装好」，让用户重装 Python——完全错误的诊断。
GUI_CLOSED_MARKS = (
    "invalid command name",
    "has been destroyed",
    "application has been destroyed",
    "window has been destroyed",
    "can't invoke",
)
GUI_CLOSED_NUDGE = (
    "【系统检查】这次运行的报错是「窗口已被关闭」（invalid command name / has been destroyed），"
    "它是用户关掉图形窗口后 turtle 继续绘图导致的，不是环境问题，也不是代码 bug。\n"
    "不要建议重装 Python / Tkinter，也不要再跑一次；直接说「窗口已关闭、游戏已退出」，"
    "然后把话题交还给用户真正问的问题。"
)
# 执行闸：用户说「运行」时，模型经常只把命令贴出来就收尾。
# 实测贪吃蛇写完、用户回「运行」，模型回一句「运行命令如下 python snake_game.py」，
# 一次 run_shell 都没调——用户看到的是「没跑」。
RUN_WORDS = ("运行", "跑一下", "跑起来", "跑一眼", "执行一下", "执行看看", "启动一下", "试一试")
# 这些词说明用户是在问「怎么运行 / 为什么跑不起来」，不是让你现在执行
RUN_ASK_WORDS = ("怎么", "如何", "为什么", "能否", "能不能", "可以吗", "吗", "?", "？")
# 澄清/否定/已经跑过：句子里出现「运行」也不是指令
RUN_NOT_NOW_WORDS = (
    "没有", "不是", "已经", "成功", "关掉", "关了", "刚才", "上次", "不需要", "别跑",
)
# 超过这个长度基本是在讨论问题，不是「现在去跑」的短指令
RUN_MAX_CHARS = 20
RUN_NUDGE = (
    "【系统检查】用户要你「运行」，但你这一轮没有成功执行任何命令，只把命令贴给了用户。\n"
    "现在必须这么做：\n"
    "1) 用 run_shell 真正执行（相对路径直接用文件名，如 `python snake_game.py`）；\n"
    "2) 有窗口的程序（turtle / pygame / tkinter）会占住前台，30 秒后会被终止——"
    "真跑了被终止就如实说明，并告诉用户在本机终端运行 `python 文件名`；\n"
    "3) 禁止只说「您可以运行此文件」却不调用工具，也禁止假称已经运行。"
)
# 任务清单提醒：工具结果会被上下文清理抹掉，所以清单每轮按需补回 prompt。
PLAN_NOTE = (
    "【当前任务清单】\n{body}\n"
    "按清单推进：完成一项立刻用 todo_write 标成 completed；"
    "全部完成后收尾总结，不要再复述清单。"
)


def _wants_edit(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是否在要求改动文件。"""
    for msg in reversed(history):
        if msg.role != "user":
            continue
        return any(w in msg.content for w in EDIT_INTENT_WORDS)
    return False


def _wants_realtime(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是否在问实时信息。"""
    for msg in reversed(history):
        if msg.role != "user":
            continue
        return any(w in msg.content for w in REALTIME_WORDS)
    return False


def _wants_create(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是否要求新建一个程序/脚本/页面这类产出物。"""
    for msg in reversed(history):
        if msg.role != "user":
            continue
        text = msg.content.lower()
        return any(w in text for w in CREATE_INTENT_WORDS) and any(
            n in text for n in CREATE_NOUNS
        )
    return False


def _wants_run(history: list[ChatMessage]) -> bool:
    """最后一条 user 消息是不是「现在就去执行」。

    实测误伤：用户说「没有，运行成功了我自己关掉了而已，但是有个问题」是在澄清，
    句子里有「运行」不等于让你再跑一次——所以长句、否定、已跑过的都不算。
    """
    for msg in reversed(history):
        if msg.role != "user":
            continue
        text = msg.content.strip()
        if not text or len(text) > RUN_MAX_CHARS:
            return False
        if not any(w in text for w in RUN_WORDS):
            return False
        if any(w in text for w in RUN_ASK_WORDS):
            return False
        return not any(w in text for w in RUN_NOT_NOW_WORDS)
    return False


# 追问句识别：模型在问「你是哪个城市」时本来就还没查，实时取证与地名取证都不该再逼它，
# 否则又会把搜索引擎按 IP 定位的默认城市当成用户所在地。带硬数据的不算追问。
CLARIFY_WORDS = ("城市", "地区", "地点", "位置", "哪里", "哪个", "哪座")
_CLARIFY_PHRASES = (
    "请问", "请告诉", "请告知", "请提供", "告诉我", "麻烦告诉", "麻烦提供",
    "需要知道", "需要提供", "无法确定", "不确定你", "例如", "比如",
)
_MISSING_WORDS = ("没有提供", "未提供", "没提供", "无法", "不清楚")
_HARD_DATA_RE = re.compile(r"\d+\s*(?:℃|°C|度|%|毫米|级)")


def asks_clarification(said: str) -> bool:
    """这句话是不是在向用户追问缺失参数（而不是在下结论）。"""
    if _HARD_DATA_RE.search(said):
        return False
    if any(p in said for p in _CLARIFY_PHRASES):
        return True
    if not any(w in said for w in CLARIFY_WORDS):
        return False
    # 没有问号也在追问的写法：「您没有提供城市信息」「请说明地区」
    return ("?" in said or "？" in said) or any(w in said for w in _MISSING_WORDS)


def _is_repeat(history: list[ChatMessage], said: str) -> bool:
    """当前回答是否与上一条 assistant 回答高度相似（重复即视为没解决问题）。"""
    if len(said) < 40:
        return False
    for msg in reversed(history):
        if msg.role == "assistant" and msg.content.strip():
            return difflib.SequenceMatcher(
                None, msg.content.strip(), said
            ).ratio() >= 0.72
    return False


def build_options(cfg: ModelConfig, permission: str = "workspace") -> ChatOptions:
    opts = ChatOptions(
        temperature=cfg.temperature,
        max_tokens=cfg.max_tokens,
        thinking=cfg.thinking,
        context_window=cfg.context_window,
        extra_body=dict(cfg.extra_body),
        keep_alive=cfg.keep_alive,
    )
    # 只有显式开启且确有注册工具时才下发，避免给不支持的后端塞未知字段
    # 只读权限下 schemas() 自己会把写工具滤掉
    if cfg.tools and tools.names():
        opts.tools = tools.schemas(permission)
    return opts


def _assistant_turn(text: str, calls: list[tuple[str, ToolCall]]) -> ChatMessage:
    return ChatMessage(
        role="assistant",
        content=text,
        tool_calls=[
            {
                "id": cid,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.args or "{}"},
            }
            for cid, tc in calls
        ],
    )


async def run_turn(
    cfg: ModelConfig,
    messages: list[ChatMessage],
    *,
    session_id: str = "",
    run_id: str = "",
    permission: str = "workspace",
    emit: Callable[[Event], Awaitable[None]] | None = None,
    trace: Trace | None = None,
    skills: list[str] | None = None,
) -> AsyncIterator[Event]:
    """一次用户输入 → 一串事件。工具循环、最大轮数都在这里。"""
    trace = trace or Trace(run_id=run_id, session_id=session_id, model=cfg.model)
    # 写工具的会话/运行/权限上下文：改动记录与权限判断都从这里取
    # interactive：有 SSE 连接才算交互式，写盘前才会弹审批（无头跑不给它挂起的机会）
    token = tools.set_context(
        session_id=session_id,
        run_id=run_id,
        permission=permission,
        changes=[],
        interactive=emit is not None,
        emit=emit,
        # 任务清单：todo_write 写这里，loop 每轮据此提醒模型
        plan=[],
        # 技能 id：load_skill 只能取这里列出的，工具清单也据此决定露不露
        skills=list(skills or []),
    )
    provider = get_provider(cfg)
    opts = build_options(cfg, permission)
    history = list(messages)

    started = time.perf_counter()
    total = Usage()
    finish = "stop"
    wrote = False        # 本轮有没有写工具真正成功
    ran = False          # 本轮有没有 run_shell 真正跑成功
    fetched = False      # 本轮有没有成功抓到网页正文
    nudged = 0           # 强制纠正轮已用次数（只兜一次，避免死循环）
    create_nudged = 0    # 新建产出物未落盘的纠正已用次数
    run_nudged = 0       # 说「运行」却没执行的纠正已用次数
    gui_nudged = 0       # 「窗口已关闭」被误诊成环境问题的纠正已用次数
    oversize_nudged = 0  # run_shell 命令过长的纠正已用次数
    weather_nudged = 0   # 实时信息强制取证已用次数
    repeat_nudged = 0    # 重复回答纠正已用次数
    digits_nudged = 0    # 数字取证纠正已用次数
    place_nudged = 0     # 地点取证纠正已用次数
    evidence: list[str] = []   # 本轮成功工具输出，供数字取证比对
    changed: list[str] = []    # 本轮写盘落到的工作区相对路径（检查命令的 when 靠它匹配）
    checked = False            # 本轮是否已跑过自动检查（每轮只跑一次）
    plan_msg: ChatMessage | None = None   # 当前任务清单的提醒消息（每轮按需补进 prompt）
    tool_cache: dict[str, tuple[bool, str]] = {}   # 只读工具结果缓存（按 name+参数）
    tool_repeats: dict[str, int] = {}              # 每个调用被请求了几次
    repeat_tool_nudged = False                     # 重复工具调用的纠正只兜一次
    step = 0

    while step < cfg.max_steps:
        step += 1
        round_at = stopwatch()
        prompt = trim(history, cfg.context_window, cfg.max_tokens)
        # 任务清单每轮补一次：工具结果会被上下文清理抹掉，清单不能跟着消失。
        # 只加到本次请求的 prompt，不写回 history，避免每轮都长一条。
        if plan_msg is not None and plan_msg not in prompt:
            prompt = [*prompt, plan_msg]
        text_parts: list[str] = []
        calls: list[tuple[str, ToolCall]] = []
        failed = False
        oversized = False     # 本轮是否出现「run_shell 命令过长」的失败
        gui_closed = False    # 本轮 run_shell 的报错是不是「窗口已被关闭」
        round_finish = ""
        round_ttft = 0

        async for ev in provider.chat_stream(prompt, opts):
            if isinstance(ev, End):
                finish = ev.reason            # 先记下，循环结束后统一发
                round_finish = ev.reason
            elif isinstance(ev, Usage):
                total.prompt_tokens += ev.prompt_tokens
                total.completion_tokens += ev.completion_tokens
                if not total.ttft_ms:
                    total.ttft_ms = ev.ttft_ms
                if not round_ttft:
                    round_ttft = ev.ttft_ms
            else:
                if isinstance(ev, TextDelta):
                    text_parts.append(ev.text)
                elif isinstance(ev, ToolCall):
                    # Ollama 有时不给 id；补一个稳定的本地 id，保证 call/result 对得上
                    calls.append((ev.id or f"call_{step}_{len(calls)}", ev))
                elif isinstance(ev, ErrorEvent):
                    failed = True
                    finish = "error"
                yield ev

        trace.add(
            "model_call",
            elapsed_ms=since(round_at),
            input={"round": step, "messages": len(prompt), "tokens": messages_tokens(prompt)},
            output={
                "chars": sum(len(t) for t in text_parts),
                "tool_calls": len(calls),
                "ttft_ms": round_ttft,
                "finish": round_finish,
            },
        )

        if failed or finish == "length":
            break
        if not calls:
            said = "".join(text_parts).strip()
            # 意图闸：说了要改文件，却一个写工具都没成功 → 追加一次强制纠正轮。
            # 这一步是 harness 的兜底，不依赖模型自觉（弱模型几乎必然踩这个坑）。
            if cfg.tools and not wrote and nudged == 0 and _wants_edit(history):
                nudged += 1
                trace.add("guard", input={"reason": "edit", "round": step},
                          output={"action": "retry"})
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="edit")
                history.append(ChatMessage(role="system", content=EDIT_NUDGE))
                continue
            # 新建闸：要「写一个程序/脚本/页面」，却只在回复里贴了代码（带代码块）→ 要求落盘。
            # 和改动闸分开计数：一个管改已有文件，一个管从零创建。
            if (
                cfg.tools and not wrote and create_nudged == 0
                and "```" in said and _wants_create(history)
            ):
                create_nudged += 1
                trace.add("guard", input={"reason": "create", "round": step},
                          output={"action": "retry", "chars": len(said)})
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="create")
                history.append(ChatMessage(role="system", content=CREATE_NUDGE))
                continue
            # 执行闸：用户说「运行」，却一次命令都没真跑，只把命令贴给用户 → 打回，要求真执行。
            if cfg.tools and not ran and run_nudged == 0 and _wants_run(history):
                run_nudged += 1
                trace.add("guard", input={"reason": "run", "round": step},
                          output={"action": "retry"})
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="run")
                history.append(ChatMessage(role="system", content=RUN_NUDGE))
                continue
            # 实时信息闸：没有成功 fetch 过正文就结束 → 强制再取证一轮。
            # 但在向用户追问缺失参数（如「你是哪个城市」）时不能触发：
            # 那种情况下还没查是正常的，逼它去 search 只会又把默认城市当成用户所在地。
            if (
                cfg.tools and weather_nudged == 0 and _wants_realtime(history)
                and not fetched and not asks_clarification(said)
            ):
                weather_nudged += 1
                trace.add("guard", input={"reason": "realtime", "round": step},
                          output={"action": "retry"})
                if said:
                    history.append(ChatMessage(role="assistant", content=said))
                    yield TextReset(reason="realtime")
                history.append(ChatMessage(role="system", content=WEATHER_NUDGE))
                continue
            # 重复回答闸：和上一轮几乎一样 → 要求换策略，不要原样复读。
            if repeat_nudged == 0 and said and _is_repeat(history, said):
                repeat_nudged += 1
                trace.add("guard", input={"reason": "repeat", "round": step},
                          output={"action": "retry"})
                history.append(ChatMessage(role="assistant", content=said))
                yield TextReset(reason="repeat")
                history.append(ChatMessage(role="system", content=REPEAT_NUDGE))
                continue
            # 数字取证闸：回答里的具体数字必须有本轮工具输出作依据，不许编造。
            missing = _unsupported_numbers(said, "\n".join(evidence)) if evidence else []
            if digits_nudged == 0 and len(missing) >= 2 and len(said) >= 30:
                digits_nudged += 1
                trace.add("guard", input={"reason": "digits", "round": step},
                          output={"action": "retry", "numbers": missing})
                history.append(ChatMessage(role="assistant", content=said))
                yield TextReset(reason="digits")
                history.append(
                    ChatMessage(
                        role="system",
                        content=DIGIT_NUDGE.format(nums="、".join(missing)),
                    )
                )
                continue
            # 地点取证闸：实时类问题里，回答的地名必须是用户说过的。
            # 实测「今天天气怎么样」会被模型套上检索结果的默认城市，数字全对、对象全错。
            # 追问句（「请问你在哪个城市」）里的「城市/地区」会被正则当成地名，要整体跳过。
            places = (
                _unsupported_places(said, _last_user_text(history))
                if _wants_realtime(history) and not asks_clarification(said)
                else []
            )
            if place_nudged == 0 and places and len(said) >= 10:
                place_nudged += 1
                trace.add("guard", input={"reason": "place", "round": step},
                          output={"action": "retry", "places": places})
                # 不把被作废的回答写回 history：模型会把它当「用户提过的内容」照抄进新回答，
                # 实测会输出「您提到的湛江赤坎」，而用户从没说过这个地名。
                yield TextReset(reason="place")
                history.append(
                    ChatMessage(role="system", content=PLACE_NUDGE)
                )
                continue
            break

        last_step = step >= cfg.max_steps
        history.append(_assistant_turn("".join(text_parts), calls))
        # 工具批次：连续的只读调用一起跑（gather），写工具/审批类逐条串行。
        # 事件仍按调用顺序发，前端看到的是「N 张卡片一起出现、按序出结果」。
        i = 0
        while i < len(calls):
            j = i + 1
            if _parallel_safe(calls[i][1].name):
                while (
                    j < len(calls)
                    and j - i < PARALLEL_MAX
                    and _parallel_safe(calls[j][1].name)
                ):
                    j += 1
            group = calls[i:j]
            # tool_call 事件在流式转发阶段已经发过了，这里只负责执行与回填结果
            outcomes = await asyncio.gather(
                *[_run_tool(cid, tc, tool_cache, tool_repeats) for cid, tc in group]
            )
            for (cid, tc), (ok, out, cost) in zip(group, outcomes):
                trace.add(
                    "tool_call",
                    elapsed_ms=cost,
                    input={"name": tc.name, "args": clip(tc.args, ARGS_CLIP)},
                    output={"ok": ok, "result": clip(out, RESULT_CLIP)},
                )
                if ok and tc.name in tools.WRITE_TOOLS:
                    wrote = True
                if ok and tc.name == "run_shell":
                    ran = True
                # 窗口被用户关掉：报错是真的，但原因不是环境问题，单独提示一次
                if tc.name == "run_shell" and any(m in out for m in GUI_CLOSED_MARKS):
                    gui_closed = True
                # 超长命令被拒：记下来，这一批跑完提示它改成「先落盘再执行」
                if not ok and tc.name == "run_shell" and "命令过长" in out:
                    oversized = True
                if ok and tc.name == "fetch":
                    fetched = True
                # search 在天气意图下会代抓正文：算作已取证，实时取证闸不再追加一轮
                if ok and tools.EMBEDDED_FETCH_MARK in out:
                    fetched = True
                if ok and out:
                    evidence.append(out)
                yield ToolResult(id=cid, ok=ok, content=out)
                # 写盘工具：把这次改动摘要发出去，前端才知道该刷新哪一块
                for ch in tools.drain_changes():
                    changed.append(ch["path"])
                    yield Change(
                        id=ch["id"],
                        call_id=cid,
                        path=ch["path"],
                        tool=ch["tool"],
                        added=ch["added"],
                        removed=ch["removed"],
                        created=ch["created"],
                    )
                history.append(
                    ChatMessage(role="tool", content=out, name=tc.name, tool_call_id=cid)
                )
                # 任务清单：todo_write 成功后推整份清单给前端，并准备下一轮的提醒
                if ok and tc.name == "todo_write":
                    items = tools.current_plan()
                    if items:
                        plan_msg = ChatMessage(
                            role="system", content=PLAN_NOTE.format(body=tools.render_plan(items))
                        )
                        trace.add("plan", input={"round": step, "items": len(items)},
                                  output={"items": items})
                        yield PlanEvent(items=items)
            i = j
        # 重复工具调用：出现第二次就提醒一次，别让弱模型把步数全耗在同一个调用上
        if not repeat_tool_nudged and max(tool_repeats.values(), default=0) >= 2:
            repeat_tool_nudged = True
            trace.add("guard", input={"reason": "repeat_tool", "round": step},
                      output={"action": "retry"})
            history.append(ChatMessage(role="system", content=REPEAT_TOOL_NUDGE))
        # 命令过长：把「先 write_file 再 run_shell 文件名」这条正确做法直接推给它
        if oversized and oversize_nudged == 0:
            oversize_nudged += 1
            trace.add("guard", input={"reason": "oversize", "round": step},
                      output={"action": "retry"})
            history.append(ChatMessage(role="system", content=OVERSIZE_NUDGE))
        # 窗口被关掉：把「这不是环境问题」讲清楚，避免它让用户重装 Python
        if gui_closed and gui_nudged == 0:
            gui_nudged += 1
            trace.add("guard", input={"reason": "gui_closed", "round": step},
                      output={"action": "retry"})
            history.append(ChatMessage(role="system", content=GUI_CLOSED_NUDGE))
        # 诊断回灌：本轮真的写了文件 → 跑一次仓库声明的检查命令。
        # 每轮只跑一次（避免「改-查-改-查」耗光步数），只读权限下不执行。
        if wrote and not checked and permission != "readonly":
            checked = True
            items = checks.discover(changed)
            if items:
                check_at = stopwatch()
                ok_all, digest, runs = await checks.run(items)
                trace.add(
                    "checks",
                    elapsed_ms=since(check_at),
                    input={
                        "changed": list(dict.fromkeys(changed))[:20],
                        "commands": [f"{c.cmd} (cwd={c.cwd})" for c in items],
                        "source": items[0].source,
                    },
                    output={"ok": ok_all, "digest": digest, "runs": runs},
                )
                if not ok_all and not last_step:
                    trace.add("guard", input={"reason": "checks", "round": step},
                              output={"action": "retry"})
                    history.append(
                        ChatMessage(role="system", content=CHECK_NUDGE.format(digest=digest))
                    )
                    continue
        if last_step:
            # 最后一步也把工具跑完再收：否则前端会留下一条只有调用、没有结果的卡片
            finish = "tool_limit"
            break

    tools.reset_context(token)
    # 收尾节点：把「这一轮到底跑成什么样」压成一条，Trace 里能一眼看到终止原因与总量
    trace.add(
        "finalize",
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        input={"finish": finish},
        output={
            "steps": step,
            "wrote": wrote,
            "fetched": fetched,
            "guards": (
                nudged + weather_nudged + repeat_nudged + digits_nudged
                + place_nudged + create_nudged + oversize_nudged + run_nudged + gui_nudged
            ),
            "prompt_tokens": total.prompt_tokens,
            "completion_tokens": total.completion_tokens,
        },
    )
    if finish != "error":
        yield total                               # 出错时 token 数不可信，干脆不发
    yield End(reason=finish, elapsed_ms=int((time.perf_counter() - started) * 1000))
