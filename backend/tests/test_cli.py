"""CLI 客户端：SSE 解析、参数压缩、管道拼接、非交互审批与退出码。"""

from __future__ import annotations

import asyncio
import json

import httpx

from app import cli

SSE = (
    'event: start\ndata: {"type": "start", "run_id": "r_1", "model_id": "m", "model": "m"}\n\n'
    'event: tool_call\ndata: {"type": "tool_call", "id": "c1", "name": "write_file",'
    ' "args": "{\\"path\\": \\"a.md\\"}"}\n\n'
    'event: approval\ndata: {"type": "approval", "id": "a_1", "call_id": "c1",'
    ' "tool": "write_file", "path": "a.md", "summary": "新建 a.md（+1 -0）", "diff": "+hi"}\n\n'
    'event: text\ndata: {"type": "text", "text": "好的"}\n\n'
    'event: end\ndata: {"type": "end", "reason": "stop", "elapsed_ms": 12}\n\n'
)


def make_handler(posts: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            return httpx.Response(
                200, headers={"X-Session-Id": "s_test"}, content=SSE.encode()
            )
        if request.url.path.startswith("/api/approvals/"):
            posts.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return handler


def test_iter_events_skips_ping_and_bad_lines():
    lines = [
        ": ping",
        "event: start",
        'data: {"type": "start", "run_id": "r_1"}',
        "",
        "data: 不是 JSON",
        'data: {"type": "text", "text": "hi"}',
    ]
    assert [e["type"] for e in cli.iter_events(lines)] == ["start", "text"]


def test_compose_input_joins_prompt_and_stdin():
    assert cli.compose_input(["审一下", "这次改动"]) == "审一下 这次改动"
    assert cli.compose_input([], "git diff 正文") == "git diff 正文"
    assert cli.compose_input(["审一下"], "diff 正文") == "审一下\n\ndiff 正文"
    assert cli.compose_input([], "") == ""


def test_short_args_and_first_line():
    assert cli.short_args('{"path": "a.md", "content": "x"}') == "path=a.md, content=x"
    assert cli.short_args("不是 json") == "不是 json"
    assert cli.short_args("") == ""
    assert len(cli.short_args("x" * 200)) <= 61
    assert cli.first_line("第一行\n第二行") == "第一行"
    assert cli.first_line("") == ""


def test_print_mode_denies_approval(capsys):
    posts: list = []
    ns = cli.build_parser().parse_args(["-p", "改一下 a.md", "--url", "http://test"])
    code = asyncio.run(cli.run(ns, transport=httpx.MockTransport(make_handler(posts))))
    out = capsys.readouterr()
    # 非交互模式没人能点同意，写盘一律拒绝，并用退出码 2 告诉调用方
    assert code == 2
    assert "好的" in out.out          # 正文只进 stdout
    assert "a.md" in out.err          # 过程信息进 stderr
    assert posts and posts[0]["allow"] is False
    assert "拒绝" in posts[0]["reason"] or posts[0]["reason"]


def test_interactive_yes_allows_write(monkeypatch, capsys):
    posts: list = []
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")
    ns = cli.build_parser().parse_args(["改一下 a.md", "--url", "http://test"])
    code = asyncio.run(cli.run(ns, transport=httpx.MockTransport(make_handler(posts))))
    assert code == 0
    assert posts and posts[0]["allow"] is True
    assert "允许" in capsys.readouterr().err


def test_connect_error_gives_actionable_message(capsys):
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no server", request=request)

    ns = cli.build_parser().parse_args(["hi", "--url", "http://test"])
    code = asyncio.run(cli.run(ns, transport=httpx.MockTransport(boom)))
    assert code == 1
    assert "连不上后端" in capsys.readouterr().err
