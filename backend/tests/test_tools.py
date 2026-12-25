"""工具注册表的边界测试：能算、能拒、能兜。"""

import asyncio
import json

import httpx

from app.agent import tools


def run(name: str, args: str) -> tuple[bool, str]:
    return asyncio.run(tools.call(name, args))


def test_calc_basic():
    ok, out = run("calc", '{"expr": "(3+4)*6"}')
    assert ok and out.endswith("= 42")


def test_calc_float_and_func():
    ok, out = run("calc", '{"expr": "round(sqrt(2)*100, 2)"}')
    assert ok and "141.42" in out


def test_calc_rejects_code_injection():
    # ast 白名单挡住函数调用属性访问与导入，不可能执行任意代码
    for expr in ["__import__('os').system('echo hi')", "open('x')"]:
        ok, out = run("calc", json.dumps({"expr": expr}))
        assert not ok


def test_calc_rejects_huge_pow():
    ok, out = run("calc", '{"expr": "2**100000"}')
    assert not ok and "指数" in out


def test_unknown_tool_lists_available():
    ok, out = run("rm_rf", "{}")
    assert not ok and "calc" in out


def test_bad_json_is_reported_not_raised():
    ok, out = run("calc", "{expr: 1+1}")
    assert not ok and "JSON" in out


def test_read_file_blocks_escape():
    ok, out = run("read_file", '{"path": "../../Windows/win.ini"}')
    assert not ok and "越界" in out


def test_glob_finds_files_by_pattern():
    ok, out = run("glob", '{"pattern": "backend/app/agent/*.py"}')
    assert ok and "backend/app/agent/tools.py" in out and "loop.py" in out


def test_grep_returns_file_line_hits():
    ok, out = run("grep", '{"pattern": "def _fetch_url", "path": "backend/app/agent", "glob": "*.py"}')
    assert ok and "tools.py:" in out and "def _fetch_url" in out


def test_grep_skips_blocked_dirs_and_bad_regex():
    ok, out = run("grep", '{"pattern": "uvicorn", "glob": "*.py"}')
    assert ok and ".venv" not in out and "node_modules" not in out
    ok, out = run("grep", '{"pattern": "([unclosed"}')
    assert not ok and "正则" in out


def test_read_file_blocks_secret_and_heavy_dirs():
    assert not run("read_file", '{"path": ".env"}')[0]
    assert not run("read_file", '{"path": ".venv/pyvenv.cfg"}')[0]
    assert not run("read_file", '{"path": "node_modules/.modules.yaml"}')[0]


def test_read_file_ok_and_reports_lines():
    ok, out = run("read_file", '{"path": "models.yaml"}')
    assert ok and out.startswith("models.yaml（") and "default:" in out


def test_list_dir_ok():
    ok, out = run("list_dir", '{"path": "backend/app"}')
    assert ok and "agent/" in out and "main.py" in out


def test_now_has_timezone():
    ok, out = run("now", "{}")
    assert ok and "UTC" in out and "星期" in out


def test_load_skill_requires_enabled(monkeypatch):
    # 没启用任何技能：工具清单里不出现 load_skill，直接调用也拒
    token = tools.set_context(skills=[])
    try:
        assert "load_skill" not in [s["function"]["name"] for s in tools.schemas()]
        ok, out = run("load_skill", '{"id": "code-review"}')
        assert not ok and "未启用" in out
    finally:
        tools.reset_context(token)


def test_load_skill_returns_body_when_enabled():
    token = tools.set_context(skills=["code-review"])
    try:
        assert "load_skill" in [s["function"]["name"] for s in tools.schemas()]
        ok, out = run("load_skill", '{"id": "code-review"}')
        assert ok and "代码审查" in out and "审查" in out
        # 只认启用列表里的 id，别的不给看
        ok, out = run("load_skill", '{"id": "doc-writing"}')
        assert not ok and "未启用" in out
    finally:
        tools.reset_context(token)


def test_fetch_retries_once_on_connect_error(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch_once(url: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")
        return "页面正文"

    monkeypatch.setattr(tools, "_fetch_once", fake_fetch_once)
    monkeypatch.setattr(tools, "FETCH_RETRY_DELAY", 0)
    ok, out = run("fetch", '{"url": "https://www.weather.com.cn/weather/101191301.shtml"}')
    assert ok and out == "页面正文" and calls["n"] == 2


def test_fetch_failure_tells_model_to_switch_source(monkeypatch):
    async def always_fail(url: str) -> str:
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    monkeypatch.setattr(tools, "_fetch_once", always_fail)
    monkeypatch.setattr(tools, "FETCH_RETRY_DELAY", 0)
    ok, out = run("fetch", '{"url": "https://www.weather.com.cn/weather/101191301.shtml"}')
    assert not ok and "已重试一次" in out and "tianqi.com" in out


def test_weather_search_adds_backup_source(monkeypatch):
    async def fake_bing(query: str, n: int) -> list[dict[str, str]]:
        if "site:tianqi.com" in query:
            return [{"title": "宿迁天气预报", "url": "https://www.tianqi.com/suqian/", "snippet": ""}]
        return [{
            "title": "宿迁天气预报",
            "url": "https://www.weather.com.cn/weather/101191301.shtml",
            "snippet": "未来三天…",
        }]

    async def fake_fetch(url: str) -> str:
        return "宿迁 3℃ 湿度 41% 北风 3级"

    monkeypatch.setattr(tools, "_bing", fake_bing)
    monkeypatch.setattr(tools, "_fetch_url", fake_fetch)
    ok, out = run("search", '{"query": "宿迁 天气", "n": 3}')
    assert ok and "天气备选源" in out and "tianqi.com/suqian" in out
    # 备选源必须排在结果前面：结果过长会被工具层截断，放尾部等于没写
    assert out.index("天气备选源") < out.index("1. ")
    # 天气意图顺带把首选页正文抓回来，省掉「search → 强制 fetch」那一轮
    assert tools.EMBEDDED_FETCH_MARK in out and "湿度 41%" in out
    # 非天气查询不追加备选段，也不代抓正文
    ok, out = run("search", '{"query": "React 18 新特性", "n": 3}')
    assert ok and "天气备选源" not in out and tools.EMBEDDED_FETCH_MARK not in out


def test_weather_city_strips_filler_words():
    assert tools._weather_city("宿迁今天天气怎么样") == "宿迁"
    assert tools._weather_city("上海明天的天气如何呢？") == "上海"
