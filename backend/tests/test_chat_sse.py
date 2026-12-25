"""端到端：真的起一个 OpenAI 兼容的假后端，走完 /api/chat 的 SSE 全链路。

前面 test_loop 用的是假 Provider（跳过了 HTTP 与事件编码），这个测试补上另一半：
HTTP → openai_compat 的 tool_calls 分片累积 → ReAct 第二次请求 → SSE 编码 → 落库。

假后端的行为由请求内容决定：第一次请求回一个 calc 工具调用，第二次（带 tool 消息）回最终答案。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.main import app


class MockVLLM(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"          # 不写 chunked，靠关闭连接结束流
    requests: list[dict] = []

    def log_message(self, *args):          # 关掉 uvicorn 式的访问日志
        pass

    def do_GET(self):                      # /v1/models
        body = json.dumps({"data": [{"id": "mock-tool-model", "max_model_len": 8192}]})
        self._send_text(body, "application/json")

    def do_POST(self):                     # /v1/chat/completions
        length = int(self.headers.get("content-length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        MockVLLM.requests.append(payload)

        has_tool_result = any(m.get("role") == "tool" for m in payload.get("messages", []))
        chunks = _final_chunks() if has_tool_result else _tool_chunks()
        self._send_text("".join(chunks), "text/event-stream")

    def _send_text(self, text: str, content_type: str) -> None:
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(data)))   # 长度已知，避免 chunked
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()


def _tool_chunks() -> list[str]:
    def ev(obj: dict) -> str:
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    return [
        ev({"choices": [{"delta": {"content": "我算一下。"}}]}),
        ev({"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "call_abc",
            "function": {"name": "calc", "arguments": '{"expr":'},        # 故意拆成两片
        }]}}]}),
        ev({"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "function": {"arguments": ' "6*7"}'},
        }]}}]}),
        ev({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
        ev({"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}),
        "data: [DONE]\n\n",
    ]


def _final_chunks() -> list[str]:
    def ev(obj: dict) -> str:
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    return [
        ev({"choices": [{"delta": {"content": "6×7 = 42。"}}]}),
        ev({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        ev({"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}}),
        "data: [DONE]\n\n",
    ]


def parse_sse(raw: str) -> list[dict]:
    out: list[dict] = []
    for block in raw.split("\n\n"):
        data = "".join(
            line[5:].strip() for line in block.splitlines() if line.startswith("data:")
        )
        if data:
            out.append(json.loads(data))
    return out


@pytest.fixture(scope="module")
def mock_backend():
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockVLLM)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def test_chat_sse_full_tool_roundtrip(mock_backend, tmp_path, monkeypatch):
    cfg = tmp_path / "models.yaml"
    cfg.write_text(
        f"""
default: mock/tool-model
providers:
  - id: mock
    label: 假后端
    kind: openai-compat
    base_url: {mock_backend}
    api_key: EMPTY
    models:
      - id: mock/tool-model
        model: mock-tool-model
        label: Mock 工具模型
        context_window: 8192
        max_tokens: 256
        tools: true
        max_steps: 3
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("HARNESS_CONFIG", str(cfg))
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "t.db"))

    from fastapi.testclient import TestClient
    from app.core import config as config_mod

    config_mod.load_settings.cache_clear()
    MockVLLM.requests.clear()

    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"input": "6*7 等于几", "model_id": "mock/tool-model"})
        assert resp.status_code == 200
        session_id = resp.headers["x-session-id"]
        assert session_id.startswith("s_")

        events = parse_sse(resp.text)
        types = [e["type"] for e in events]

        assert types[0] == "start"
        assert "tool_call" in types and "tool_result" in types
        assert types[-3:] == ["usage", "trace", "end"]

        call = next(e for e in events if e["type"] == "tool_call")
        assert call["name"] == "calc" and call["id"] == "call_abc"
        assert json.loads(call["args"])["expr"] == "6*7"        # 两片参数必须拼完整

        result = next(e for e in events if e["type"] == "tool_result")
        assert result["ok"] is True and "42" in result["content"]

        usage = next(e for e in events if e["type"] == "usage")
        assert usage["prompt_tokens"] == 51                    # 11 + 40，跨步累加
        assert usage["completion_tokens"] == 16
        assert events[-1]["reason"] == "stop"

        # 每条回答带一份执行轨迹：会话准备 → 上下文装配 → 意图判定 → 两轮模型调用 → 工具 → 收尾
        trace = next(e for e in events if e["type"] == "trace")["trace"]
        node_names = [n["node"] for n in trace["nodes"]]
        assert node_names[0] == "session"
        assert node_names[1] == "context"
        assert "intent" in node_names
        assert node_names[-1] == "finalize"
        assert node_names.count("model_call") == 2
        assert node_names.count("tool_call") == 1
        assert trace["steps"] == 2 and trace["tool_calls"] == 1
        tool_node = next(n for n in trace["nodes"] if n["node"] == "tool_call")
        assert tool_node["input"]["name"] == "calc" and tool_node["output"]["ok"] is True

    # 上游收到两次请求，第二次带着 assistant.tool_calls 与 tool 回填
    assert len(MockVLLM.requests) == 2
    second = MockVLLM.requests[1]["messages"]
    assert [m["role"] for m in second][-2:] == ["assistant", "tool"]
    assert second[-2]["tool_calls"][0]["function"]["name"] == "calc"
    assert second[-1]["tool_call_id"] == "call_abc"

    # 工具结果确实落库了（刷新会话还能看到最终答案）
    from app.store.db import get_store

    messages = get_store().messages(session_id)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert "42" in messages[-1]["content"]
    # 刷新会话再看，轨迹跟着回答一起回来了
    assert messages[-1]["trace"]["trace_id"] == trace["trace_id"]
    assert [n["node"] for n in messages[-1]["trace"]["nodes"]][0] == "session"


def test_at_mention_injects_file_context(mock_backend, tmp_path, monkeypatch):
    """输入里的 @README.md 要在第一次上游请求里变成一条 system 消息。"""
    cfg = tmp_path / "models.yaml"
    cfg.write_text(
        f"""
default: mock/tool-model
providers:
  - id: mock
    label: 假后端
    kind: openai-compat
    base_url: {mock_backend}
    api_key: EMPTY
    models:
      - id: mock/tool-model
        model: mock-tool-model
        label: Mock 工具模型
        context_window: 8192
        max_tokens: 256
        tools: false
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("HARNESS_CONFIG", str(cfg))
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "t.db"))
    # 把工作区指到一个只有 README.md 的临时目录，断言才不会被真实仓库内容干扰
    (tmp_path / "README.md").write_bytes("# 假仓库\n\n这是一份被 @ 引用的说明。\n".encode())
    monkeypatch.setenv("HARNESS_WORKSPACE", str(tmp_path))

    from fastapi.testclient import TestClient
    from app.core import config as config_mod

    config_mod.load_settings.cache_clear()
    MockVLLM.requests.clear()

    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"input": "@README.md 这份说明说了什么", "model_id": "mock/tool-model"})
        assert resp.status_code == 200
        assert json.loads(resp.headers["x-context-files"]) == ["README.md"]

    first = MockVLLM.requests[0]["messages"]
    systems = [m["content"] for m in first if m["role"] == "system"]
    assert any("### README.md" in s and "这是一份被 @ 引用的说明" in s for s in systems)
    # 用户原文照旧，@ 没有被吃掉
    assert first[-1]["role"] == "user" and first[-1]["content"].startswith("@README.md")
