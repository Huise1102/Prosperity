"""工具注册表：M3 ReAct 闭环的工具面。

设计取舍：
- **注册即暴露**：`@tool` 装饰器登记 schema，loop 只问 `schemas()`，不认具体工具。
- **执行有三道闸**：12s 超时、4000 字截断、异常翻成可读文本。工具炸了不能让 SSE 断。
- **文件工具锁在工作区内**：模型会幻觉出 `/etc/passwd` 或 `../../`，这里一律拒；
  规则与 HTTP 文件接口共用 `core/workspace.py`。
  没做 shell 工具是故意的——最小闭环不需要，风险收益比太差。
"""

from __future__ import annotations

import ast
import asyncio
import fnmatch
import html as _html
import json
import math
import operator
import os
import re
import subprocess
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator
from urllib.parse import quote

import httpx

from ..core import workspace
from ..core.events import Approval
from . import approvals, allowlist, changes, skills

MAX_OUTPUT = 4000          # 单个工具结果进上下文的硬上限
TOOL_TIMEOUT = 12.0        # 单个工具执行上限
# 检索类工具的返回量：它们的结果会跟着后续每一轮重发，宁少勿多
GLOB_MAX_FILES = 200
GREP_MAX_HITS = 80
GREP_MAX_BYTES = 512_000   # 跳过超大文件（压缩产物、数据文件）
# 路径规则统一在 core/workspace.py，HTTP 文件接口用的是同一套
MAX_READ_BYTES = workspace.MAX_READ_BYTES
# 一次 read_file 最多读几个文件：再多就是变相把整个仓库塞进上下文
BATCH_READ_MAX = 8
# 批量读时单个文件的配额：总量有 4000 字上限，不配额的话第二个文件会被整体截掉
BATCH_ITEM_CHARS = 1800

Handler = Callable[[dict[str, Any]], Awaitable[str]]

# 会改动机器状态的工具：只读权限下既不暴露也不执行
WRITE_TOOLS = {"write_file", "edit_file", "run_shell"}
# MCP 工具来自第三方 server，能力未知：只读档下同样不暴露、不执行，工作区档下每次调用都走审批
MCP_PREFIX = "mcp__"
SHELL_TIMEOUT = 30.0
PERMISSIONS = ("readonly", "workspace", "full")

# 一次 run 的上下文（session / run / 权限 / 本次产生的改动 / 任务清单），由 loop 设置
_CTX: ContextVar[dict[str, Any]] = ContextVar("tool_ctx", default={})
# search 在天气意图下代抓正文时，输出里会带这个标记，loop 据此认定「已取证」
EMBEDDED_FETCH_MARK = "已代为抓取"
# 任务清单：状态与渲染标记都在这里，前端只认这三种状态
PLAN_STATUS = ("pending", "in_progress", "completed")
PLAN_MAX_ITEMS = 20
PLAN_CONTENT_MAX = 200
PLAN_MARK = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}


class Denied(Exception):
    """被权限或用户拒绝：这不是 bug，要原样转成一句人话回给模型。"""


def set_context(**kwargs: Any):
    """loop 在开跑前调用；返回值交给 reset_context。"""
    return _CTX.set(kwargs)


def reset_context(token) -> None:
    _CTX.reset(token)


def permission() -> str:
    value = _CTX.get().get("permission") or "workspace"
    return value if value in PERMISSIONS else "workspace"


def _push_change(change: dict[str, Any]) -> None:
    """把改动摘要塞进本次 run 的收集桶；没设上下文（单测/直接调用）就丢掉。"""
    bucket = _CTX.get().get("changes")
    if bucket is not None:
        bucket.append(change)


def drain_changes() -> list[dict[str, Any]]:
    bucket = _CTX.get().get("changes")
    if not bucket:
        return []
    out = list(bucket)
    bucket.clear()
    return out


@dataclass(slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Handler

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


_REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, parameters: dict[str, Any]):
    """把一个 async 函数登记成工具。参数名与 schema 由调用方负责一致。"""

    def deco(fn: Handler) -> Handler:
        _REGISTRY[name] = Tool(name, description, parameters, fn)
        return fn

    return deco


def schemas(permission_level: str | None = None) -> list[dict[str, Any]]:
    """给上游的工具清单。只读权限下不出现写工具与 MCP 工具；没启用技能时不出现 load_skill。"""
    level = permission_level or permission()
    skill_ids = _CTX.get().get("skills") or []
    out: list[dict[str, Any]] = []
    for t in _REGISTRY.values():
        if level == "readonly" and (t.name in WRITE_TOOLS or t.name.startswith(MCP_PREFIX)):
            continue
        if t.name == "load_skill" and not skill_ids:
            continue
        out.append(t.schema())
    return out


def names() -> list[str]:
    return list(_REGISTRY)


def catalog() -> list[dict[str, Any]]:
    """给设置页用的只读清单（含描述，schema 之外的东西不暴露）。"""
    return [
        {"name": t.name, "description": t.description, "parameters": t.parameters}
        for t in _REGISTRY.values()
    ]


async def call(name: str, args_json: str) -> tuple[bool, str]:
    """执行工具，永不抛异常：返回 (ok, 文本)。"""
    if name in WRITE_TOOLS and permission() == "readonly":
        return False, f"当前权限是「只读」，{name} 不可用。要改文件请先在 设置 → 通用 → 权限 里放开。"
    if name.startswith(MCP_PREFIX) and permission() == "readonly":
        return False, (
            f"当前权限是「只读」，MCP 工具 {name} 会执行外部 server 的副作用操作，不执行。"
            "要调用请先在 设置 → 通用 → 权限 里改为「工作区内修改」。"
        )

    t = _REGISTRY.get(name)
    if t is None:
        return False, f"没有这个工具：{name}。可用：{', '.join(names()) or '（空）'}"

    raw = (args_json or "").strip()
    try:
        args = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        return False, f"参数不是合法 JSON：{exc}. 原始参数：{raw[:200]}"
    if not isinstance(args, dict):
        return False, "参数必须是 JSON 对象，例如 {\"expr\": \"1+1\"}"

    # 审批可能要等几分钟，这段时间不能算进 12s 的工具超时里
    gated = name in WRITE_TOOLS or name.startswith(MCP_PREFIX)
    budget = TOOL_TIMEOUT + (approvals.TIMEOUT if (gated and _needs_approval()) else 0)
    if name == "run_shell":
        budget += SHELL_TIMEOUT
    try:
        if name.startswith(MCP_PREFIX):
            await _mcp_gate(name, args)
        out = await asyncio.wait_for(t.handler(args), timeout=budget)
    except Denied as exc:
        return False, str(exc)
    except asyncio.TimeoutError:
        return False, f"工具 {name} 超过 {TOOL_TIMEOUT:.0f}s 未返回，已放弃"
    except Exception as exc:                      # noqa: BLE001 - 工具内部任何异常都要兜住
        # 业务异常（ValueError/FileNotFoundError/Denied）直接把原话给模型看，
        # 不要套一层 `ValueError('...')` 的 repr，否则模型读到的是一堆引号和括号。
        if isinstance(exc, (ValueError, FileNotFoundError)):
            return False, f"工具 {name} 执行失败：{exc}"
        return False, f"工具 {name} 执行失败：{type(exc).__name__}: {exc}"

    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    if len(text) > MAX_OUTPUT:
        text = f"{text[:MAX_OUTPUT]}\n…（已截断，原长 {len(text)} 字符）"
    return True, text


# ── 内置工具 ────────────────────────────────────────────────

@tool(
    "now",
    "获取当前本地时间（含时区、星期）。问今天几号/几点/距某天多久时用它。",
    {"type": "object", "properties": {}, "required": []},
)
async def _now(_: dict[str, Any]) -> str:
    # 用 datetime 而不是 strftime('%z')：Windows 上 %z 有时返回空串
    t = datetime.now().astimezone()
    offset = t.strftime("%z") or "+0000"
    weekday = "一二三四五六日"[t.weekday()]
    return (
        f"{t.strftime('%Y-%m-%d %H:%M:%S')} "
        f"(UTC{offset[:3]}:{offset[3:]}, 星期{weekday}, epoch={int(t.timestamp())})"
    )


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs, "round": round, "min": min, "max": max,
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10,
    "floor": math.floor, "ceil": math.ceil,
}
_MAX_POW_EXP = 64


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("只支持数字常量")
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_POW_EXP:
            raise ValueError(f"指数不能超过 {_MAX_POW_EXP}，避免炸内存")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
    ):
        return _FUNCS[node.func.id](*[_eval_node(a) for a in node.args])
    raise ValueError(f"不支持的表达式成分：{type(node).__name__}")


@tool(
    "calc",
    "计算纯算术表达式（+ - * / // % **、abs/round/sqrt/log 等），只算数字，不能带变量或单位。",
    {
        "type": "object",
        "properties": {
            "expr": {"type": "string", "description": "例如 (1+2)*3 或 sqrt(2)*100"}
        },
        "required": ["expr"],
    },
)
async def _calc(args: dict[str, Any]) -> str:
    expr = str(args.get("expr") or "").strip()
    if not expr:
        raise ValueError("缺少 expr")
    if len(expr) > 300:
        raise ValueError("表达式过长（>300 字符）")
    tree = ast.parse(expr, mode="eval")
    value = _eval_node(tree)
    if isinstance(value, float):
        if math.isinf(value) or math.isnan(value):
            raise ValueError("结果是 inf/nan")
        text = f"{value:.10g}"
    else:
        text = str(value)
    return f"{expr} = {text}"


def _safe_path(raw: str) -> Path:
    """把用户给的相对路径锁在工作区内（规则见 core/workspace）。"""
    return workspace.resolve_in_root(raw)


@tool(
    "list_dir",
    "列出工作目录下某一层的直接子项。不传 path 则列工作区根。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的路径，如 backend/app"}
        },
        "required": [],
    },
)
async def _list_dir(args: dict[str, Any]) -> str:
    target = _safe_path(str(args.get("path") or ""))
    if not target.exists():
        raise FileNotFoundError(f"路径不存在：{workspace.display(target)}")
    if not target.is_dir():
        raise NotADirectoryError(f"不是目录：{workspace.display(target)}")

    rows: list[str] = []
    for entry in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name)):
        if workspace.is_blocked(entry.name):
            continue
        rel = workspace.display(entry)
        if entry.is_dir():
            rows.append(f"{rel}/")
        else:
            try:
                rows.append(f"{rel}  {entry.stat().st_size}B")
            except OSError:
                rows.append(str(rel))
    shown = workspace.display(target)
    head = f"{shown} 下 {len(rows)} 项："
    return "\n".join([head, *[f"- {r}" for r in rows]]) if rows else f"{head}（空）"


def _iter_workspace_files(base: Path) -> Iterator[Path]:
    """遍历工作区文件，整枝跳过被禁止的目录（.git / node_modules / .venv …）。

    不能用 Path.rglob：它没法剪枝，走到 node_modules 里会直接把 12s 超时耗光。
    """
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not workspace.is_blocked(d))
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """把 glob 转成正则：`**` 递归、`*` 不跨目录、`?` 单字符。"""
    parts = [p for p in pattern.replace("\\", "/").split("/") if p not in ("", ".")]
    rx: list[str] = []
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            rx.append("(?:.*/)?")
            continue
        seg = re.escape(part).replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        rx.append(seg if last else seg + "/")
    return re.compile("^" + "".join(rx) + "$")


@tool(
    "glob",
    "按文件名/路径模式找工作区里的文件，支持 ** 递归，如 **/*.py、frontend/src/**/*.tsx。",
    {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob 模式，如 **/*.md"},
            "path": {"type": "string", "description": "搜索起点（相对工作区根），默认根目录"},
        },
        "required": ["pattern"],
    },
)
async def _glob(args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        raise ValueError("缺少 pattern")
    base = _safe_path(str(args.get("path") or ""))
    if not base.is_dir():
        raise NotADirectoryError(f"不是目录：{workspace.display(base)}")

    regex = _glob_regex(pattern)
    hits: list[str] = []
    for path in _iter_workspace_files(base):
        if not regex.match(workspace.display(path)):
            continue
        hits.append(workspace.display(path))
        if len(hits) >= GLOB_MAX_FILES:
            hits.append(f"…（超过 {GLOB_MAX_FILES} 个，已截断，请缩小 pattern 或指定 path）")
            break
    if not hits:
        return f"没有匹配「{pattern}」的文件。"
    return f"匹配「{pattern}」的文件（{len(hits)}）：\n" + "\n".join(f"- {h}" for h in hits)


@tool(
    "grep",
    "在工作区文本文件里按正则搜内容，返回「文件:行号: 内容」。定位代码时先用它，不要盲目读文件。",
    {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则表达式，如 def _fetch|class .*Tool"},
            "path": {"type": "string", "description": "搜索起点（相对工作区根），默认根目录"},
            "glob": {"type": "string", "description": "只搜匹配该模式的文件，如 *.py"},
            "ignore_case": {"type": "boolean", "description": "是否忽略大小写，默认 false"},
        },
        "required": ["pattern"],
    },
)
async def _grep(args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        raise ValueError("缺少 pattern")
    base = _safe_path(str(args.get("path") or ""))
    if not base.is_dir():
        raise NotADirectoryError(f"不是目录：{workspace.display(base)}")
    file_glob = str(args.get("glob") or "*").strip() or "*"
    flags = re.IGNORECASE if args.get("ignore_case") else 0
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"正则不合法：{exc}") from None

    hits: list[str] = []
    scanned = 0
    for path in _iter_workspace_files(base):
        if not fnmatch.fnmatch(path.name, file_glob):
            continue
        try:
            if path.stat().st_size > GREP_MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        scanned += 1
        for no, line in enumerate(text.splitlines(), 1):
            if not regex.search(line):
                continue
            hits.append(f"{workspace.display(path)}:{no}: {line.strip()[:200]}")
            if len(hits) >= GREP_MAX_HITS:
                hits.append(f"…（超过 {GREP_MAX_HITS} 条命中，已截断，请缩小 pattern 或加 glob）")
                return f"「{pattern}」命中（已截断）：\n" + "\n".join(hits)
    if not hits:
        return f"在 {scanned} 个文件里没有匹配「{pattern}」的内容。"
    return f"「{pattern}」命中（{len(hits)}）：\n" + "\n".join(hits)


@tool(
    "read_file",
    "读取工作区内的文本文件（UTF-8，≤200KB）。一次读多个文件用 paths（最多 8 个），比分多次调用省一轮。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的路径，如 README.md"},
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "一次读多个文件（最多 8 个），每个文件的结果单独成段",
            },
        },
        "required": [],
    },
)
async def _read_file(args: dict[str, Any]) -> str:
    raw_paths = args.get("paths")
    if isinstance(raw_paths, list) and raw_paths:
        if len(raw_paths) > BATCH_READ_MAX:
            raise ValueError(f"一次最多读 {BATCH_READ_MAX} 个文件，多了就分批")
        blocks: list[str] = []
        for item in raw_paths:
            name = str(item or "").strip()
            if not name:
                continue
            try:
                body = _read_one(name)
                if len(body) > BATCH_ITEM_CHARS:
                    body = body[:BATCH_ITEM_CHARS] + "\n…（该文件按批读上限截断）"
                blocks.append(body)
            except (ValueError, OSError) as exc:
                blocks.append(f"### {name}\n读取失败：{exc}")
        if not blocks:
            raise ValueError("paths 里没有有效路径")
        return "\n\n".join(blocks)

    raw = str(args.get("path") or "").strip()
    if not raw:
        raise ValueError("缺少 path（或改用 paths 一次读多个）")
    return _read_one(raw)


def _read_one(raw: str) -> str:
    """读单个文件，返回「路径（N 行）: 正文」；大小与路径规则统一在这里。"""
    target = _safe_path(raw)
    if not target.is_file():
        raise FileNotFoundError(f"不是文件：{raw}")
    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        raise ValueError(f"文件太大（{size} 字节 > {MAX_READ_BYTES}），换个更小的目标")

    text = target.read_text(encoding="utf-8", errors="replace")
    rel = workspace.display(target)
    lines = text.count("\n") + 1
    return f"{rel}（{lines} 行）:\n{text}"


def set_call(call_id: str) -> None:
    """把当前正在执行的 tool_call id 记进上下文，改动记录才能挂回那张卡片。"""
    ctx = dict(_CTX.get())
    ctx["call_id"] = call_id
    _CTX.set(ctx)


def _needs_approval() -> bool:
    """工作区内修改档 + 交互式 run（有 SSE 连接）才逐次确认；完全访问不拦。"""
    return permission() == "workspace" and bool(_CTX.get().get("interactive"))


async def _gate(
    *,
    tool: str,
    path: str,
    summary: str,
    diff: str,
    added: int = 0,
    removed: int = 0,
    created: bool = False,
) -> None:
    """执行前的确认闸：发 approval 事件 → 等前端结论 → 不批就抛 Denied。"""
    if not _needs_approval():
        return

    ctx = _CTX.get()
    emit = ctx.get("emit")
    pending = approvals.create(
        run_id=ctx.get("run_id", ""),
        call_id=ctx.get("call_id", ""),
        tool=tool,
        path=path,
        summary=summary,
        diff=diff[:8000],
    )
    if emit is not None:
        await emit(
            Approval(
                id=pending.id,
                call_id=pending.call_id,
                tool=tool,
                path=path,
                summary=summary,
                added=added,
                removed=removed,
                created=created,
                diff=pending.diff,
            )
        )
    allow, reason = await approvals.wait(pending)
    if not allow:
        raise Denied(
            f"用户没有批准这次操作（{reason}），什么都没执行。"
            "可以换个做法，或者等用户自己动手。"
        )


async def _gate_write(tool: str, path: str, before: str, after: str) -> None:
    added, removed = changes.counts(before, after)
    await _gate(
        tool=tool,
        path=path,
        summary=("新建 " if not before else "修改 ") + f"{path}（+{added} −{removed}）",
        diff=changes.unified(before, after, path, context=2),
        added=added,
        removed=removed,
        created=not before,
    )


async def _mcp_gate(name: str, args: dict[str, Any]) -> None:
    """MCP 工具来自第三方 server，能力未知：工作区内修改档下每次调用都问一次。

    没有文件路径可展示，参数本身就是最像「改动预览」的东西。
    """
    if not _needs_approval():
        return
    # 白名单里声明过的 MCP 工具免逐次确认（只认精确名或正则，不支持前缀）
    if allowlist.tool_allowed(name):
        return
    await _gate(
        tool=name,
        path="mcp",
        summary=f"调用 MCP 工具 {name}",
        diff=json.dumps(args, ensure_ascii=False, indent=2),
    )


async def _gate_shell(command: str, cwd: str) -> None:
    # 白名单命中就放行：测试、类型检查、只读查询这类命令每次弹审批，只会让人无脑点同意
    if allowlist.matches(command):
        return
    await _gate(
        tool="run_shell",
        path=cwd,
        summary=f"执行命令：{command if len(command) <= 60 else command[:60] + '…'}",
        diff=f"$ {command}\n# cwd: {cwd}",
    )


def _ids() -> tuple[str, str, str]:
    ctx = _CTX.get()
    return ctx.get("session_id", ""), ctx.get("run_id", ""), ctx.get("call_id", "")


MAX_WRITE_BYTES = 400_000


def _read_text(target: Path) -> str:
    raw = target.read_bytes()
    if b"\x00" in raw[:2048]:
        raise ValueError(f"{workspace.display(target)} 是二进制文件，不在这里改")
    return raw.decode("utf-8", errors="replace")


def _write_text(target: Path, text: str) -> None:
    data = text.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ValueError(f"内容 {len(data)} 字节，超过 {MAX_WRITE_BYTES} 上限")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _shape(text: str) -> dict[str, Any]:
    """结构指纹：字节/行数/标题层级分布/加粗标记数/首行。

    写盘后拿它对比前后，让「到底改没改到」变成可核对的事实，
    而不是由模型自述「已完成」。
    """
    lines = text.splitlines()
    heads: dict[int, int] = {}
    for line in lines:
        m = re.match(r"^\s{0,3}(#{1,6})\s", line)
        if m:
            lvl = len(m.group(1))
            heads[lvl] = heads.get(lvl, 0) + 1
    return {
        "bytes": len(text.encode("utf-8")),
        "lines": len(lines),
        "headings": heads,
        "bold": text.count("**") // 2,
        "first": lines[0][:80] if lines else "",
    }


def _verify_line(before: str, after: str) -> str:
    """压缩成一行的写后校验，直接回给模型：不允许它对着 +0 −0 说「已放大」。"""
    b, a = _shape(before), _shape(after)
    deltas: list[str] = []
    for key, label in (("bytes", "字节"), ("lines", "行数"), ("bold", "加粗")):
        if b[key] != a[key]:
            deltas.append(f"{label} {b[key]}→{a[key]}")
    if b["headings"] != a["headings"]:
        deltas.append(f"标题层级 {_fmt_heads(b['headings'])}→{_fmt_heads(a['headings'])}")
    changed = "；".join(deltas) if deltas else "无任何结构变化"
    warn = ""
    if sum(b["headings"].values()) > sum(a["headings"].values()):
        # 典型误改：`# 标题` → `**# 标题**`，`#` 不再在行首，这个标题已经不是标题了
        warn = (
            "\n⚠ 有标题不再是标题（`#` 被包进了加粗里）。Markdown 正确写法是 "
            "`# **标题文字**`，`#` 必须留在行首。"
        )
    return (
        f"校验：{changed}。当前 {a['lines']} 行 / {a['bytes']} 字节 / "
        f"加粗 {a['bold']} 处 / 标题 {_fmt_heads(a['headings'])} / 首行：{a['first']}"
        + warn
    )


def _fmt_heads(heads: dict[int, int]) -> str:
    if not heads:
        return "无"
    return " ".join(f"h{lvl}×{n}" for lvl, n in sorted(heads.items()))


@tool(
    "write_file",
    "新建或整份覆盖文本文件；只改局部几行请用 edit_file。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的文件路径，必须来自用户或工具结果，不要猜不存在的文件"},
            "content": {"type": "string", "description": "文件的完整新内容"},
        },
        "required": ["path", "content"],
    },
)
async def _write_file(args: dict[str, Any]) -> str:
    rel = str(args.get("path") or "").strip()
    content = args.get("content")
    if not rel:
        raise ValueError("缺少 path")
    if not isinstance(content, str):
        raise ValueError("content 必须是字符串")

    target = workspace.resolve_in_root(rel)
    if target.is_dir():
        raise ValueError(f"这是目录，不是文件：{rel}")

    existed = target.is_file()
    before = _read_text(target) if existed else ""
    if before == content:
        raise ValueError(
            f"{workspace.display(target)} 的内容与你要写入的完全一致，本次未写入任何字节。"
            "这不是一次成功的修改：请换一个真正会改变文件的方案，"
            "或者如实告诉用户没有可改的地方。"
        )
    # 防误覆盖：把一份长文档"整份替换"成一小段，几乎都是模型把 before 内容丢了。
    # 真要大改也应该走 edit_file 分段替换，让改动可看、可回退、可核对。
    if len(before) > 1500 and len(content) < len(before) * 0.25:
        raise ValueError(
            f"拒绝整份覆盖：{workspace.display(target)} 现有 {len(before)} 字符，"
            f"你要写入的只有 {len(content)} 字符（缩到 {len(content) * 100 // max(len(before), 1)}%）。"
            "这通常意味着原文内容被丢掉了。要改局部请用 edit_file；"
            "确实要整份重写，请先用 read_file 取全文再写回完整内容。"
        )

    # 先校验体积，再落盘：避免写了一半才报错
    if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
        raise ValueError(f"内容 {len(content.encode('utf-8'))} 字节，超过 {MAX_WRITE_BYTES} 上限")

    await _gate_write("write_file", workspace.display(target), before, content)

    _write_text(target, content)
    session_id, run_id, call_id = _ids()
    summary = changes.record(
        session_id=session_id,
        run_id=run_id,
        call_id=call_id,
        path=workspace.display(target),
        tool="write_file",
        before=before,
        after=content,
        created=not existed,
    )
    _push_change(summary)
    verb = "新建" if not existed else "覆盖"
    rows = content.count("\n") + (0 if content.endswith("\n") else 1)
    return (
        f"已{verb} {summary['path']}（{rows} 行）："
        f"+{summary['added']} −{summary['removed']}\n"
        + _verify_line(before, content)
    )


@tool(
    "edit_file",
    "把文件里一段唯一命中的原文替换成新内容（str_replace）；改前先 read_file。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的路径"},
            "old": {"type": "string", "description": "要被替换的原文，必须与文件内容逐字符一致（含缩进）"},
            "new": {"type": "string", "description": "替换后的内容；传空串等于删除这段"},
        },
        "required": ["path", "old", "new"],
    },
)
async def _edit_file(args: dict[str, Any]) -> str:
    rel = str(args.get("path") or "").strip()
    old = args.get("old")
    new = args.get("new")
    if not rel:
        raise ValueError("缺少 path")
    if not isinstance(old, str) or not old:
        raise ValueError("old 不能为空；要整份重写请用 write_file")
    if not isinstance(new, str):
        raise ValueError("new 必须是字符串（删除这段就传空串）")

    target = workspace.resolve_in_root(rel)
    if not target.is_file():
        raise FileNotFoundError(f"文件不存在：{rel}")
    text = _read_text(target)

    hits = text.count(old)
    if hits == 0:
        raise ValueError(
            "文件里找不到这段文本；先用 read_file 看清原文（注意缩进、换行、"
            "`#` 后面的空格、以及 `**` 是否真的存在）。不要拿自己总结里的文字去匹配。"
        )
    if hits > 1:
        raise ValueError(f"这段文本在文件里出现 {hits} 次，改不准；请带上前后文让 old 唯一")

    after = text.replace(old, new, 1)
    if after == text:
        raise ValueError(
            "old 与 new 完全相同，替换后文件不会有任何变化（本次未写入）。"
            "这不是一次成功的修改。如果目标是改字号/字体/颜色这类文件里根本不存在的属性，"
            "请先说明「这个文件里表达不了」，给出可选项让用户确认，不要用空改动冒充完成。"
        )
    await _gate_write("edit_file", workspace.display(target), text, after)
    _write_text(target, after)
    session_id, run_id, call_id = _ids()
    summary = changes.record(
        session_id=session_id,
        run_id=run_id,
        call_id=call_id,
        path=workspace.display(target),
        tool="edit_file",
        before=text,
        after=after,
        created=False,
    )
    _push_change(summary)
    return (
        f"已修改 {summary['path']}：+{summary['added']} −{summary['removed']} 行\n"
        + _verify_line(text, after)
    )


def _decode(raw: bytes) -> str:
    """Windows 上的控制台输出常是 GBK：先按 UTF-8，再退 GBK，最后带替换解码。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _kill_tree(pid: int) -> None:
    """超时要连子进程一起收：只杀 shell 会留下孤儿进程占着端口/文件。"""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=10,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        os.kill(pid, 9)
    except OSError:
        pass


@tool(
    "run_shell",
    "在工作区执行一条命令并返回输出（stdout+stderr，≤30s）。改文件请用 write_file/edit_file。",
    {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "要执行的命令，如 git status --short"},
            "cwd": {"type": "string", "description": "相对工作区的运行目录，默认工作区根"},
        },
        "required": ["command"],
    },
)
async def _run_shell(args: dict[str, Any]) -> str:
    command = str(args.get("command") or "").strip()
    if not command:
        raise ValueError("缺少 command")
    if len(command) > 2000:
        raise ValueError("命令过长（>2000 字符）")

    raw_cwd = str(args.get("cwd") or "").strip()
    cwd = workspace.resolve_in_root(raw_cwd) if raw_cwd else workspace.root()
    if not cwd.is_dir():
        raise ValueError(f"运行目录不存在：{workspace.display(cwd)}")

    await _gate_shell(command, workspace.display(cwd))

    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=SHELL_TIMEOUT)
    except asyncio.TimeoutError:
        _kill_tree(proc.pid)
        raise TimeoutError(f"命令超过 {SHELL_TIMEOUT:.0f}s 没结束，已连同子进程终止") from None

    text = _decode(out or b"").strip()
    code = proc.returncode
    body = text or "（无输出）"
    return f"$ {command}\n(exit={code}, cwd={workspace.display(cwd)})\n{body}"


# ── 任务清单 ────────────────────────────────────────────────

def current_plan() -> list[dict[str, str]]:
    """当前任务清单（loop 每轮拿来注入提醒；没调过 todo_write 就是空）。"""
    return [dict(x) for x in (_CTX.get().get("plan") or [])]


def render_plan(items: list[dict[str, str]]) -> str:
    done = sum(1 for i in items if i.get("status") == "completed")
    body = "\n".join(
        f"{PLAN_MARK.get(i.get('status', ''), '[ ]')} {i.get('content', '')}" for i in items
    )
    return f"任务清单（{done}/{len(items)} 完成）：\n{body}"


@tool(
    "todo_write",
    "维护当前任务清单：传完整列表（覆盖式），逐项标 pending / in_progress / completed。"
    "多步骤任务开头先列 3-6 项，做完一项就更新一次；一次性小改动不要用它。",
    {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "description": "完整任务清单，按执行顺序排列",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "一件事，一句话说清"},
                        "status": {
                            "type": "string",
                            "enum": list(PLAN_STATUS),
                            "description": "默认 pending",
                        },
                    },
                    "required": ["content"],
                },
            }
        },
        "required": ["items"],
    },
)
async def _todo_write(args: dict[str, Any]) -> str:
    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("items 必须是非空数组")
    if len(raw_items) > PLAN_MAX_ITEMS:
        raise ValueError(f"清单最多 {PLAN_MAX_ITEMS} 项，多了就拆成两阶段")

    items: list[dict[str, str]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValueError("每一项必须是 {content, status} 对象")
        content = str(raw.get("content") or "").strip()
        if not content:
            raise ValueError("content 不能为空")
        if len(content) > PLAN_CONTENT_MAX:
            raise ValueError(f"单条内容不能超过 {PLAN_CONTENT_MAX} 字符")
        status = str(raw.get("status") or "pending").strip()
        if status not in PLAN_STATUS:
            raise ValueError(f"status 只能是 {'/'.join(PLAN_STATUS)}，收到 {status!r}")
        items.append({"content": content, "status": status})

    bucket = _CTX.get().get("plan")
    if bucket is not None:
        bucket.clear()
        bucket.extend(items)
    return render_plan(items)


# ── 技能按需加载 ────────────────────────────────────────────

@tool(
    "load_skill",
    "读取一条已启用技能的完整规范；任务与菜单里某条相关时先调它再照做。",
    {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "技能 id，例如 code-review"}
        },
        "required": ["id"],
    },
)
async def _load_skill(args: dict[str, Any]) -> str:
    skill_id = str(args.get("id") or "").strip()
    if not skill_id:
        raise ValueError("缺少 id")
    enabled = [str(x) for x in (_CTX.get().get("skills") or [])]
    if skill_id not in enabled:
        raise ValueError(
            f"技能 {skill_id} 未启用，本会话可用：{', '.join(enabled) or '（无）'}"
        )
    skill = skills.get_skill(skill_id)
    if not skill:
        raise ValueError(f"技能文件不存在：{skill_id}")
    return f"### {skill['name']}（{skill['id']}）\n{skill['body']}"


# ── 联网搜索 ────────────────────────────────────────────────

SEARCH_TIMEOUT = 20.0
SEARCH_MAX_RESULTS = 6
SEARCH_MAX_CHARS = 1200        # 结果进上下文的硬上限：它会跟着后续每一轮重发
WEATHER_BODY_CHARS = 700       # 天气意图代抓正文的长度：够覆盖今天/明天两天的数据

_SEARCH_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

_TAG_RE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    """去标签 + 解码 HTML 实体 + 折叠空白。"""
    text = _TAG_RE.sub("", text or "")
    text = _html.unescape(text)
    return " ".join(text.split())


# 口语化词会把搜索引擎带偏（「苏州 今天 天气」→ 去掉「今天」才命中天气站）
_SEARCH_STOPWORDS = (
    "今天", "今天天气", "现在", "此刻", "目前", "当前", "帮我", "一下", "一下呗",
    "请问", "查一下", "查询", "想知道", "我想", "的", "是", "吗", "呢", "啊", "吧",
)

# 天气现象/状态词：query 里带了这些词，搜索引擎会返回「下雪新闻」而非「天气预报」。
# 归一化成「地名 天气」，才能命中 weather.com.cn / tianqi.com 这类权威天气站。
_WEATHER_INTENT_WORDS = (
    "下雪", "降雪", "下雨", "降雨", "下不下雨", "有没有雪", "有雪", "降雪量",
    "晴天", "阴天", "多云", "气温", "温度", "降温", "升温", "冷吗", "热吗",
    "下不下", "会不会下", "几点下",
)


def _normalize_query(query: str) -> str:
    """去掉口语化停用词 + 折叠空白，得到更利于搜索引擎命中的紧实关键词。

    额外处理：天气意图（含天气现象词）归一成「地名 天气」，避免搜到新闻而非预报。
    """
    # 天气意图：把天气现象词替换成「天气」这个能命中天气站的核心词
    has_weather = any(w in query for w in _WEATHER_INTENT_WORDS)
    if has_weather and "天气" not in query:
        for w in _WEATHER_INTENT_WORDS:
            query = query.replace(w, " ")
        query = query + " 天气"
    for w in _SEARCH_STOPWORDS:
        query = query.replace(w, " ")
    query = " ".join(query.split())
    return query


def _bing_base() -> str:
    """国内可直连的必应；可被 BING_BASE_URL 覆盖。"""
    return os.environ.get("BING_BASE_URL", "https://cn.bing.com").rstrip("/")


async def _bing(query: str, n: int) -> list[dict[str, str]]:
    """必应 HTML 搜索（免费、免 key、国内可达）。解析 b_algo 结果项。"""
    url = f"{_bing_base()}/search"
    params = {"q": query, "setlang": "zh-hans", "count": str(n)}
    headers = {"User-Agent": _SEARCH_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(url, params=params, headers=headers)
        resp.raise_for_status()
        page = resp.text

    results: list[dict[str, str]] = []
    for block in re.findall(r'<li class="b_algo".*?</li>', page, re.DOTALL):
        if len(results) >= n:
            break
        link_m = re.search(r'<h2[^>]*><a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.DOTALL)
        if not link_m:
            continue
        snippet_m = re.search(r"<p[^>]*>(.*?)</p>", block, re.DOTALL)
        results.append({
            "title": _clean(link_m.group(2)),
            "url": _html.unescape(link_m.group(1)),
            "snippet": _clean(snippet_m.group(1)) if snippet_m else "",
        })
    return results


async def _tavily(query: str, n: int) -> list[dict[str, str]]:
    """Tavily 兜底（需要 TAVILY_API_KEY，结果质量更好）。"""
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key:
        raise ValueError("未配置 TAVILY_API_KEY")
    url = "https://api.tavily.com/search"
    payload = {"api_key": key, "query": query, "max_results": n, "search_depth": "basic"}
    async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return [
        {"title": r.get("title") or "", "url": r.get("url") or "", "snippet": r.get("content") or ""}
        for r in data.get("results") or []
    ]


@tool(
    "search",
    "联网搜索，返回标题、链接与摘要。时效信息（天气/新闻/价格）先用它；query 用精炼实体词。",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "搜索关键词，用精炼实体词，如「苏州天气预报」「React 18 新特性」"},
            "n": {"type": "integer", "description": "结果数（1-8），默认 3"},
        },
        "required": ["query"],
    },
)
async def _search(args: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("缺少 query")
    if len(query) > 300:
        raise ValueError("搜索词过长（>300 字符）")
    n = int(args.get("n") or 3)
    n = max(1, min(n, 8))

    # 归一化：去掉「今天/现在/帮我」等口语词，让关键词更紧实、更好命中
    normalized = _normalize_query(query)

    results: list[dict[str, str]] = []
    errors: list[str] = []
    # Tavily（若配了 key）优先，质量高；否则走必应
    fetchers = [_tavily, _bing] if os.environ.get("TAVILY_API_KEY", "").strip() else [_bing]
    for query_candidate in (normalized, query):
        if results:
            break
        for fetcher in fetchers:
            try:
                results = await fetcher(query_candidate, n)
                if results:
                    break
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"{fetcher.__name__}: {exc}")

    if not results:
        detail = "；".join(errors) or "无可用来源"
        return f"搜索「{query}」没有结果（{detail}）。"

    lines = [f"「{query}」的搜索结果（{len(results)} 条）："]
    # 天气意图：中国天气网偶发 DNS 抖动，顺手补一条 tianqi.com 的备选链接。
    # 模型 fetch 首选页面失败时，直接换这条抓，不用重新想检索词。
    # 放在结果前面：结果过长会被工具层截断，备选源放尾部等于没写。
    weather = _is_weather_query(query)
    backup: list[dict[str, str]] = []
    if weather:
        backup = await _weather_backup(normalized or query)
        if backup:
            lines.append("天气备选源（首选页面抓不到时，改抓这条）：")
            for r in backup:
                lines.append(f"- {r['title'].strip() or r['url']}\n   {r['url'].strip()}")

    # 天气意图直接代抓首选页正文：省掉「search → 强制 fetch」那一整轮请求，
    # 也让实时取证闸不再追加纠正轮（正文已经在手里了）。
    body = await _weather_body(results, backup) if weather else ""
    if body:
        lines.append(f"以下正文{EMBEDDED_FETCH_MARK}，可直接据此回答，不必再调 fetch：")
        lines.append(body)

    for i, r in enumerate(results, 1):
        title = r["title"].strip() or "（无标题）"
        url = r["url"].strip()
        snippet = r["snippet"].strip()
        line = f"{i}. {title}"
        if url:
            line += f"\n   {url}"
        if snippet:
            line += f"\n   {snippet[:160]}"
        lines.append(line)

    out = "\n".join(lines)
    # 工具输出会跟着后面每一轮重发，掐住总量比事后掩码便宜
    if len(out) > SEARCH_MAX_CHARS:
        out = out[:SEARCH_MAX_CHARS] + "\n…（结果过长，已截断）"
    return out


async def _weather_body(results: list[dict[str, str]], backup: list[dict[str, str]]) -> str:
    """天气检索时顺手抓一个权威页的正文，失败就返回空串（不影响搜索结果）。"""
    candidates: list[str] = [r["url"].strip() for r in backup[:1]]
    candidates += [
        r["url"].strip()
        for r in results
        if "weather.com.cn" in r.get("url", "") or "tianqi.com" in r.get("url", "")
    ]
    candidates += [r["url"].strip() for r in results[:1]]
    for url in dict.fromkeys(candidates):     # 去重且保序
        if not url.startswith(("http://", "https://")):
            continue
        try:
            text = await _fetch_url(url)
        except (httpx.HTTPError, ValueError):
            continue
        if text and "无法抓取正文" not in text:
            return f"（来源：{url}）\n{_weather_text_slice(text)}"
    return ""


def _weather_text_slice(text: str) -> str:
    """天气页正文前面全是导航/城市列表，从真正的数据段开始截，才不会被噪音吃掉额度。"""
    for marker in ("当前位置", "湿度", "℃"):
        idx = text.find(marker)
        if idx > 40:
            return text[max(0, idx - 40):][:WEATHER_BODY_CHARS]
    return text[:WEATHER_BODY_CHARS]


def _is_weather_query(query: str) -> bool:
    return "天气" in query or any(w in query for w in _WEATHER_INTENT_WORDS)


async def _weather_backup(query: str) -> list[dict[str, str]]:
    """只取 tianqi.com 的天气页；失败不影响主结果。

    用去掉口语词后的城市名去搜：带「今天/怎么样」会搜到百科和新闻，
    反而搜不出天气站（实测「宿迁今天天气怎么样」优先命中百度百科）。
    """
    city = _weather_city(query)
    for q in (f"{city} 天气预报 site:tianqi.com", f"{city} 天气"):
        try:
            found = await _bing(q, 3)
        except (httpx.HTTPError, ValueError):
            continue
        hits = [r for r in found if "tianqi.com" in r.get("url", "")][:1]
        if hits:
            return hits
    return []


_WEATHER_NOISE = ("今天", "明天", "后天", "现在", "当前", "怎么样", "如何", "多少度", "多少",
                  "查询", "一下", "天气", "的", "呢", "吗", "？", "?")


def _weather_city(query: str) -> str:
    """从「宿迁今天天气怎么样」这类问句里取出城市名。"""
    city = query
    for word in _WEATHER_NOISE:
        city = city.replace(word, " ")
    city = " ".join(city.split())
    return city or query


# ── 网页正文抓取 ─────────────────────────────────────────────

FETCH_TIMEOUT = 20.0
FETCH_MAX_CHARS = 1500
FETCH_MAX_BYTES = 1_500_000

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|svg|head)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE
)


def _html_to_text(page: str) -> str:
    """把 HTML 转成尽量干净的正文文本（去脚本/样式，取标题 + 主体文本）。"""
    page = _SCRIPT_STYLE_RE.sub(" ", page)
    title_m = re.search(r"<title[^>]*>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
    title = _clean(title_m.group(1)) if title_m else ""
    # 用换行分隔块级元素，保留段落结构
    page = re.sub(r"<(br|/p|/div|/li|/h[1-6]|/tr)[^>]*>", "\n", page, flags=re.IGNORECASE)
    text = _clean(page)
    if title and title not in text:
        text = f"{title}\n{text}"
    return text


# 天气页核心数据：<h1>13日（今天）</h1><p class="wea">小雨</p><p class="tem">6℃</p><p class="win">北风</p>
_WEATHER_ITEM_RE = re.compile(
    r"<li[^>]*>\s*<h1[^>]*>(.*?)</h1>.*?"
    r"<p[^>]*class=\"[^\"]*wea[^\"]*\"[^>]*>(.*?)</p>.*?"
    r"<p[^>]*class=\"[^\"]*tem[^\"]*\"[^>]*>(.*?)</p>.*?"
    r"<p[^>]*class=\"[^\"]*win[^\"]*\"[^>]*>(.*?)</p>",
    re.DOTALL,
)


def _extract_weather(page: str, title: str) -> str | None:
    """检测并紧凑提取中国天气网（weather.com.cn）的 7 天预报核心数据。

    只保留「日期 + 天气现象 + 温度 + 风力」这组真正有用的信息，
    丢弃导航/城市列表/生活指数/新闻资讯等海量噪音——否则模型会被噪音淹没、
    定位不到「今天」的数据，甚至误把别处新闻里的「下雪」当成答案。
    """
    items = _WEATHER_ITEM_RE.findall(page)
    if not items:
        return None
    lines = [f"【{title}】" if title else ""]
    for day, wea, tem, win in items:
        day = _clean(day)
        wea = _clean(wea)
        tem = _clean(tem)
        win = _clean(win)
        if not day and not wea and not tem:
            continue
        seg = f"{day} {wea} {tem}"
        if win:
            seg += f" {win}"
        lines.append(seg.strip())
    if len(lines) <= 1:
        return None
    return "\n".join(lines)


FETCH_RETRY_DELAY = 0.5
FETCH_RETRY_HINT = (
    "这多半是 DNS 解析或连接抖动（getaddrinfo failed 属于这一类），"
    "不要就此回答「无法获取实时数据」：直接换 search 结果里的另一个链接再 fetch，"
    "天气类优先换结果里列出的「天气备选源」（如 tianqi.com）"
)


async def _fetch_url(url: str) -> str:
    """抓取网页正文，返回纯文本（最多 FETCH_MAX_CHARS 字符）。

    连接级失败（DNS/连接/读超时）重试一次：实测偶发的 getaddrinfo 抖动
    在 500ms 后重试基本就恢复了。HTTP 状态错误不重试，重试也没用。
    """
    try:
        return await _fetch_once(url)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
        await asyncio.sleep(FETCH_RETRY_DELAY)
        try:
            return await _fetch_once(url)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as retry_exc:
            raise ValueError(f"抓取 {url} 失败（已重试一次）：{retry_exc}。{FETCH_RETRY_HINT}") from None
    except httpx.HTTPError as exc:
        raise ValueError(f"抓取 {url} 失败：{exc}。{FETCH_RETRY_HINT}") from None


async def _fetch_once(url: str) -> str:
    headers = {
        "User-Agent": _SEARCH_UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }
    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT, follow_redirects=True, max_redirects=5
    ) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        # 只抓文本型内容；二进制（pdf/图片等）直接说明
        ctype = resp.headers.get("content-type", "")
        if "text" not in ctype and "html" not in ctype and "xml" not in ctype and "json" not in ctype:
            return f"该地址返回的是 {ctype or '未知'} 类型内容，不是可读文本，无法抓取正文。"
        raw = resp.content
    if len(raw) > FETCH_MAX_BYTES:
        raw = raw[:FETCH_MAX_BYTES]

    page = raw.decode("utf-8", errors="replace")
    title_m = re.search(r"<title[^>]*>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
    title = _clean(title_m.group(1)) if title_m else ""

    # 天气页优先走紧凑提取，拿到的就是「今天 小雨 6℃」这种干净数据
    weather = _extract_weather(page, title)
    text = weather if weather else _html_to_text(page)
    if len(text) > FETCH_MAX_CHARS:
        text = text[:FETCH_MAX_CHARS] + f"\n…（正文过长，已截断到 {FETCH_MAX_CHARS} 字符）"
    return text or "（页面没有可读文本内容）"


@tool(
    "fetch",
    "抓取网页正文（纯文本），只支持 http/https。search 拿到链接后用它读具体内容。",
    {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "要抓取的完整 URL，如 https://www.weather.com.cn/weather/101190401.shtml"}
        },
        "required": ["url"],
    },
)
async def _fetch(args: dict[str, Any]) -> str:
    url = str(args.get("url") or "").strip()
    if not url:
        raise ValueError("缺少 url")
    if not url.startswith(("http://", "https://")):
        raise ValueError("url 必须是 http/https 开头的完整地址")
    if len(url) > 2000:
        raise ValueError("url 过长")
    return await _fetch_url(url)
