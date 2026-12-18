"""MCP 服务接入：把 MCP server 的工具映射进工具注册表，一处配置全线可用。

设计取舍：
- **只做 stdio**：`mcp` 子进程最常见、最通用；HTTP/SSE 传输等需要时再加。
- **懒启动 + 可失败**：server 连不上/工具列不出时只打日志，不阻塞主进程启动；
  Agent 循环里工具清单是动态的，MCP 挂了就是少了几个工具，不影响别的。
- **一处配置**：`data/mcp.yaml` 声明 server（name + command + args + env），
  启动时加载一次，工具以 `mcp__<server>__<tool>` 命名注册进全局注册表。
- **调用有闸**：复用 tools.call 的三道闸（超时/截断/异常兜底），MCP 工具走同一路径。

配置示例（data/mcp.yaml）：
    servers:
      - name: filesystem
        command: npx
        args: ["-y", "@modelcontextprotocol/server-filesystem", "C:/some/dir"]
        env: {}
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import yaml

from ..core.config import REPO_ROOT
from . import tools

log = logging.getLogger("harness.mcp")

MCP_TOOL_TIMEOUT = 30.0

# 存活的 MCP 连接（exit_stack），进程关闭时统一回收
_exit_stacks: list[AsyncExitStack] = []


def _config_path() -> Path:
    return Path(os.environ.get("MCP_CONFIG") or REPO_ROOT / "data" / "mcp.yaml")


def load_servers() -> list[dict[str, Any]]:
    """读取 data/mcp.yaml；不存在或写坏就返回空，不阻塞启动。"""
    path = _config_path()
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        log.warning("mcp.yaml 解析失败：%s", exc)
        return []
    servers = data.get("servers") or []
    return [s for s in servers if isinstance(s, dict) and s.get("name")]


async def _run_async(command: str, args: list[str], env: dict[str, str]):
    """非阻塞启动一个 MCP 子进程，返回 (read_stream, write_stream, exit_stack)。"""
    # 延迟导入，避免没装 mcp SDK 时整个模块 import 就崩
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    merged_env = dict(os.environ)
    merged_env.update(env or {})

    params = StdioServerParameters(command=command, args=args, env=merged_env)
    exit_stack = AsyncExitStack()
    try:
        read_stream, write_stream = await exit_stack.enter_async_context(stdio_client(params))
        session = await exit_stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        return session, exit_stack
    except BaseException:
        await exit_stack.aclose()
        raise


def _to_json_schema(schema: Any) -> dict[str, Any]:
    """MCP 的 inputSchema 已是 JSON Schema，可直接当 OpenAI function parameters 用。"""
    if isinstance(schema, dict):
        return schema
    return {"type": "object", "properties": {}}


async def register_all() -> list[str]:
    """启动所有配置的 MCP server，把它们的工具注入全局注册表。返回注册成功的工具名。"""
    registered: list[str] = []
    for server in load_servers():
        name = server.get("name", "").strip()
        command = server.get("command", "").strip()
        args = [str(a) for a in (server.get("args") or [])]
        env = {str(k): str(v) for k, v in (server.get("env") or {}).items()}
        if not name or not command:
            log.warning("mcp.yaml 里 %r 缺少 name/command，跳过", name)
            continue

        try:
            session, exit_stack = await _run_async(command, args, env)
        except Exception as exc:  # noqa: BLE001
            log.warning("MCP server %r 启动失败：%s", name, exc)
            continue

        try:
            result = await asyncio.wait_for(session.list_tools(), timeout=15.0)
            tool_list = result.tools or []
        except Exception as exc:  # noqa: BLE001
            log.warning("MCP server %r 列工具失败：%s", name, exc)
            await exit_stack.aclose()
            continue

        # 持有 session 引用，否则调用时会丢失上下文
        for t in tool_list:
            fq_name = f"mcp__{name}__{t.name}"
            desc = t.description or f"MCP 工具 {t.name}（来自 server {name}）"
            _register_bridge(fq_name, desc, _to_json_schema(t.inputSchema), session, t.name)
            registered.append(fq_name)

        # 持有 exit_stack 引用，进程关闭时统一回收
        _exit_stacks.append(exit_stack)
        log.info("MCP server %r 已接入 %d 个工具", name, len(tool_list))
    return registered


async def aclose_all() -> None:
    """关闭所有 MCP 连接（lifespan shutdown 时调用）。"""
    stacks, _exit_stacks[:] = list(_exit_stacks), []
    for stack in stacks:
        try:
            await stack.aclose()
        except Exception as exc:  # noqa: BLE001
            log.debug("关闭 MCP 连接出错（已忽略）：%s", exc)


def _register_bridge(
    fq_name: str,
    description: str,
    parameters: dict[str, Any],
    session: Any,
    tool_name: str,
) -> None:
    """把 MCP 工具包装成一个本地 tool，塞进注册表。"""

    async def _handler(args: dict[str, Any]) -> str:
        try:
            result = await asyncio.wait_for(
                session.call_tool(tool_name, arguments=args),
                timeout=MCP_TOOL_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise TimeoutError(f"MCP 工具 {tool_name} 超过 {MCP_TOOL_TIMEOUT:.0f}s 未返回") from None

        if getattr(result, "isError", False):
            return f"MCP 工具 {tool_name} 返回错误。"

        pieces: list[str] = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            if text is not None:
                pieces.append(str(text))
        return "\n".join(pieces) if pieces else "（工具没有返回文本内容）"

    tools.tool(fq_name, description, parameters)(_handler)
