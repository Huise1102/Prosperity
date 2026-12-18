"""工具注册表的边界测试：能算、能拒、能兜。"""

import asyncio
import json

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
