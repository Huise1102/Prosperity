"""本地模型服务：端点解析与无命令保护。"""

from __future__ import annotations

from types import SimpleNamespace

from app.core import localsvc


def test_endpoint_parses_host_and_port():
    assert localsvc._endpoint("http://127.0.0.1:18001/v1") == ("127.0.0.1", 18001)
    assert localsvc._endpoint("https://api.deepseek.com/v1") == ("api.deepseek.com", 443)
    assert localsvc._endpoint("http://localhost/v1") == ("localhost", 80)


def test_unknown_provider_is_not_configured():
    s = localsvc.status("__missing__")
    assert s["configured"] is False
    assert s["connected"] is False
    assert s["running"] is False
    assert localsvc.start("__missing__")["ok"] is False


def test_start_without_command_is_refused(monkeypatch):
    fake = SimpleNamespace(
        start_command="",
        start_cwd="",
        base_url="http://127.0.0.1:9/v1",
    )
    monkeypatch.setattr(localsvc, "_provider", lambda _pid: fake)
    r = localsvc.start("probe")
    assert r["ok"] is False
    assert "启动命令" in r["error"]


def test_stop_unowned_service_is_safe(monkeypatch):
    fake = SimpleNamespace(
        start_command="echo hi",
        start_cwd="",
        base_url="http://127.0.0.1:9/v1",
    )
    monkeypatch.setattr(localsvc, "_provider", lambda _pid: fake)
    r = localsvc.stop("probe")
    assert r["ok"] is True
    assert r["running"] is False
