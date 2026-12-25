"""命令行入口：把同一个后端当成 CLI 来用（第四种外壳）。

设计取舍：
- **只做客户端**：不复制任何 Agent 逻辑，全部走 `/api/chat` 的 SSE，协议一改三端同时生效。
- **不加依赖**：httpx 已在 requirements 里；SSE 解析和渲染都是纯标准库。
- **过程信息进 stderr**：正文进 stdout，所以 `harness -p "..." > out.md` 拿到的是干净回答。
- **审批在终端里问**：打印 diff 后等 y/N，再把结论 POST 回 `/api/approvals/{id}`；
  非交互模式（`-p`）一律按拒绝处理，绝不在没人看的时候改盘。
- **退出码**：0 正常收尾，1 上游/网络错误，2 有人拒绝写盘，130 被 Ctrl+C 打断。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any, AsyncIterator, Iterable

import httpx

DEFAULT_URL = os.environ.get("HARNESS_URL") or "http://127.0.0.1:8765"
ARGS_CLIP = 60
LINE_CLIP = 100


# ── 纯函数：方便单测，不碰网络 ──────────────────────────────

def iter_events(lines: Iterable[str]) -> list[dict[str, Any]]:
    """SSE 文本行 → 事件 dict 列表；`:` 开头的注释（心跳）和坏行直接跳过。"""
    out: list[dict[str, Any]] = []
    for raw in lines:
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        try:
            ev = json.loads(line[5:].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("type"):
            out.append(ev)
    return out


def compose_input(parts: list[str], stdin_text: str = "") -> str:
    """参数里的提示词 + 管道输入拼成一条消息；两边都空就返回空串。"""
    prompt = " ".join(parts).strip()
    extra = (stdin_text or "").strip()
    if extra and prompt:
        return f"{prompt}\n\n{extra}"
    return prompt or extra


def short_args(raw: str, limit: int = ARGS_CLIP) -> str:
    """工具参数压成一行：`{"path": "a.md"} → a.md` 这类形如 key=value 的短串。"""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        obj = None
    if isinstance(obj, dict):
        text = ", ".join(f"{k}={v}" for k, v in obj.items())
    return text if len(text) <= limit else text[:limit] + "…"


def first_line(text: str, limit: int = LINE_CLIP) -> str:
    body = (text or "").strip().splitlines()
    line = body[0].strip() if body else ""
    return line if len(line) <= limit else line[:limit] + "…"


# ── 终端渲染 ────────────────────────────────────────────────

class Renderer:
    """正文写 stdout，工具/审批/告警写 stderr（`-p` 下重定向 stdout 才有意义）。"""

    def __init__(self, plain: bool = False) -> None:
        self.plain = plain
        self._ends_nl = True

    def text(self, chunk: str) -> None:
        if not chunk:
            return
        sys.stdout.write(chunk)
        sys.stdout.flush()
        self._ends_nl = chunk.endswith("\n")

    def finish(self) -> None:
        """收尾补一个换行，免得 stderr 的提示挤在正文最后一个字后面。"""
        if not self._ends_nl:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self._ends_nl = True

    def note(self, line: str) -> None:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()

    def reasoning(self, chunk: str, show: bool) -> None:
        if show and chunk:
            self.note(chunk)

    def reset(self, reason: str) -> None:
        self.note(f"[重置] {reason}")

    def tool_call(self, ev: dict[str, Any]) -> None:
        self.note(f"> {ev.get('name', 'tool')}({short_args(str(ev.get('args') or ''))})")

    def tool_result(self, ev: dict[str, Any]) -> None:
        mark = "ok  " if ev.get("ok") else "FAIL"
        self.note(f"  {mark} {first_line(str(ev.get('content') or ''))}")

    def change(self, ev: dict[str, Any]) -> None:
        self.note(f"  ± {ev.get('path', '')} +{ev.get('added', 0)} -{ev.get('removed', 0)}")

    def plan(self, ev: dict[str, Any]) -> None:
        items = ev.get("items") or []
        if not isinstance(items, list):
            return
        done = sum(1 for i in items if isinstance(i, dict) and i.get("status") == "completed")
        self.note(f"[任务清单] {done}/{len(items)} 完成")
        mark = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
        for item in items:
            if not isinstance(item, dict):
                continue
            self.note(f"  {mark.get(str(item.get('status')), '[ ]')} {item.get('content', '')}")

    def approval(self, ev: dict[str, Any], allow: bool) -> None:
        head = f"[审批] {ev.get('summary') or ev.get('tool')} → {'允许' if allow else '拒绝'}"
        self.note(head)
        diff = str(ev.get("diff") or "")
        if diff:
            for line in diff.splitlines()[:40]:
                self.note(f"    {line}")

    def error(self, ev: dict[str, Any]) -> None:
        self.note(f"[错误] {ev.get('message') or ev.get('code') or '未知错误'}")

    def end(self, ev: dict[str, Any], stats: bool) -> None:
        self.finish()
        if stats:
            self.note(
                f"[统计] finish={ev.get('reason', '')} 耗时 {ev.get('elapsed_ms', 0)}ms"
            )


# ── 网络流程 ────────────────────────────────────────────────

async def aiter_events(resp: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """流式读取 SSE；边收边解析，不把整轮回答攒在内存里。"""
    pending: list[str] = []
    async for line in resp.aiter_lines():
        pending.append(line)
        if line.strip():
            continue
        for ev in iter_events(pending):
            yield ev
        pending = []
    for ev in iter_events(pending):
        yield ev


def decide(plain: bool) -> tuple[bool, str]:
    """审批结论：交互模式问一句，非交互模式一律拒绝。"""
    if plain:
        return False, "非交互模式默认拒绝写盘"
    try:
        answer = input("允许这次操作？[y/N] ").strip().lower()
    except EOFError:
        return False, "没有读到输入"
    return answer in ("y", "yes"), ""


async def send_decision(
    client: httpx.AsyncClient, url: str, approval_id: str, allow: bool, reason: str
) -> None:
    try:
        await client.post(
            f"{url}/api/approvals/{approval_id}",
            json={"allow": allow, "reason": reason},
        )
    except httpx.HTTPError:
        pass                                   # 审批可能已超时收掉，不该把整轮打断


def read_stdin() -> str:
    """有管道输入就读进来；交互式终端（isatty）不阻塞等待。"""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return ""
        return sys.stdin.read()
    except OSError:
        return ""


async def run(ns: argparse.Namespace, *, transport: httpx.AsyncBaseTransport | None = None) -> int:
    url = (ns.url or DEFAULT_URL).rstrip("/")
    payload: dict[str, Any] = {
        "input": compose_input(ns.prompt, read_stdin()),
        "permission": ns.permission or ("readonly" if ns.print else "workspace"),
        "skills": ns.skill or [],
    }
    if not payload["input"]:
        print("用法：python -m app.cli [选项] \"你的问题\"（也可用管道输入）", file=sys.stderr)
        return 2
    if ns.model:
        payload["model_id"] = ns.model
    if ns.session:
        payload["session_id"] = ns.session

    renderer = Renderer(plain=ns.print)
    denied = failed = False
    session_id = ""

    async with httpx.AsyncClient(timeout=None, transport=transport) as client:
        try:
            async with client.stream("POST", f"{url}/api/chat", json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    print(f"请求失败（HTTP {resp.status_code}）：{body[:500]}", file=sys.stderr)
                    return 1
                session_id = resp.headers.get("X-Session-Id", "")
                async for ev in aiter_events(resp):
                    kind = ev.get("type")
                    if kind == "text":
                        renderer.text(str(ev.get("text") or ""))
                    elif kind == "reasoning":
                        renderer.reasoning(str(ev.get("text") or ""), ns.thinking)
                    elif kind == "text_reset":
                        renderer.reset(str(ev.get("reason") or ""))
                    elif kind == "tool_call":
                        renderer.tool_call(ev)
                    elif kind == "tool_result":
                        renderer.tool_result(ev)
                    elif kind == "change":
                        renderer.change(ev)
                    elif kind == "plan":
                        renderer.plan(ev)
                    elif kind == "approval":
                        allow, reason = decide(ns.print)
                        if not allow:
                            denied = True
                        await send_decision(client, url, str(ev.get("id") or ""), allow, reason)
                        renderer.approval(ev, allow)
                    elif kind == "error":
                        renderer.error(ev)
                        failed = True
                    elif kind == "end":
                        renderer.end(ev, ns.stats)
        except httpx.ConnectError:
            print(
                f"连不上后端 {url}：先在 backend 目录起 uvicorn（--port 8765），或用 --url 指定地址",
                file=sys.stderr,
            )
            return 1

    renderer.finish()
    if session_id:
        renderer.note(f"[会话] {session_id}（加 --session {session_id} 可继续）")
    if failed:
        return 1
    return 2 if denied else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="harness",
        description="Prosperity Harness 命令行入口（连本地 8765 后端，协议与网页端一致）",
    )
    p.add_argument("prompt", nargs="*", help="问题或指令；不传时读管道输入")
    p.add_argument("-p", "--print", action="store_true",
                   help="非交互：只输出正文到 stdout，写盘审批一律拒绝")
    p.add_argument("--permission", choices=("readonly", "workspace", "full"),
                   help="权限档位（默认：交互式 workspace，-p 时 readonly）")
    p.add_argument("--model", help="模型 id，例如 cloud/qwen3-30b-a3b")
    p.add_argument("--session", help="续接已有会话 id（见上一轮的 [会话] 提示）")
    p.add_argument("--skill", action="append", help="本轮启用的技能 id，可重复")
    p.add_argument("--url", default=DEFAULT_URL, help=f"后端地址（默认 {DEFAULT_URL}）")
    p.add_argument("--stats", action="store_true", help="结束打印 finish 与耗时")
    p.add_argument("--thinking", action="store_true", help="打印模型的思考过程到 stderr")
    return p


def main(argv: list[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(ns))
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
