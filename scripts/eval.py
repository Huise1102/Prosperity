"""金标集冒烟评测：固定几个问题，断言轮数 / 工具链 / 关键内容，输出可对比的数字。

真模型不可控，所以断言只放在「稳定成立」的特征上：用没用某个工具、轮数是否超标、
答案里有没有关键字符串。它不替代人工评估，只负责回答一个问题：这次改造之后，
基本链路有没有退化。

用法（后端要先起来，默认 http://127.0.0.1:8765）：
    cd backend
    ..\\.venv\\Scripts\\python.exe ..\\scripts\\eval.py
    ..\\.venv\\Scripts\\python.exe ..\\scripts\\eval.py --only weather --url http://127.0.0.1:8000
    ..\\.venv\\Scripts\\python.exe ..\\scripts\\eval.py --skip weather

退出码：0 全部通过；1 有用例失败；2 连不上后端。
"""

from __future__ import annotations

import argparse
import json
import sys

import httpx

DEFAULT_URL = "http://127.0.0.1:8765"

# 每条：问题、必须动用的工具（命中任意一个即可）、轮数上限、答案里至少命中一个的关键词
CASES: list[dict] = [
    {
        "name": "calc",
        "input": "6*7 等于几？必须用 calc 工具算，不要心算。",
        "tools": ["calc"],
        "rounds": 3,
        "text": ["42"],
    },
    {
        "name": "now",
        "input": "现在几点了？用 now 工具查，别猜。",
        "tools": ["now"],
        "rounds": 3,
        "text": [],
    },
    {
        "name": "grep",
        "input": "用 grep 找到 `class Trace` 定义在哪个文件，只回答文件路径。",
        "tools": ["grep"],
        "rounds": 3,
        "text": ["trace.py"],
    },
    {
        "name": "batch_read",
        "input": "用一次 read_file（paths 参数）同时读 backend/app/agent/checks.py 和 "
                 "backend/app/agent/allowlist.py，各用一句话概括职责。",
        "tools": ["read_file"],
        "rounds": 3,
        "text": ["检查", "白名单"],
        "text_mode": "any",
    },
    {
        "name": "weather",
        "input": "宿迁今天天气怎么样？",
        "tools": ["search"],
        "rounds": 5,
        "text": [],
    },
    {
        # 负例：用户没说地点。期望是「先问地点」，连 search 都不该调
        "name": "weather_no_city",
        "input": "今天天气怎么样？",
        "tools": [],
        "tools_absent": ["search", "fetch"],
        "rounds": 2,
        "text": ["城市", "地区", "哪里", "哪个"],
        "text_mode": "any",
        # 不能出现温度；也不能复述被作废的那一版里用户没提过的地点
        "text_absent": ["℃", "°C", "您提到"],
    },
]


def parse_sse(lines: list[str]) -> list[dict]:
    out: list[dict] = []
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


def run_case(client: httpx.Client, url: str, case: dict) -> dict:
    body = {"input": case["input"], "permission": "readonly"}
    lines: list[str] = []
    with client.stream("POST", f"{url}/api/chat", json=body) as resp:
        if resp.status_code != 200:
            return {"case": case, "ok": False, "why": f"HTTP {resp.status_code}"}
        for line in resp.iter_lines():
            lines.append(line)

    events = parse_sse(lines)
    # 守卫触发会作废上一版回答（text_reset）：不清掉的话，被纠正的错误文本也会算进答案
    buf: list[str] = []
    for ev in events:
        if ev.get("type") == "text":
            buf.append(str(ev.get("text") or ""))
        elif ev.get("type") == "text_reset":
            buf.clear()
    text = "".join(buf)
    used = [str(ev.get("name")) for ev in events if ev.get("type") == "tool_call"]
    usage = next((ev for ev in events if ev.get("type") == "usage"), {})
    end = next((ev for ev in events if ev.get("type") == "end"), {})
    trace = next((ev.get("trace") for ev in events if ev.get("type") == "trace"), {}) or {}
    rounds = sum(1 for n in trace.get("nodes") or [] if n.get("node") == "model_call")

    why: list[str] = []
    if case["tools"] and not any(t in used for t in case["tools"]):
        why.append(f"没有用 {'/'.join(case['tools'])}（实际 {used or '无'}）")
    forbidden = [t for t in case.get("tools_absent") or [] if t in used]
    if forbidden:
        why.append(f"不该调用 {'/'.join(forbidden)}（实际 {used or '无'}）")
    if rounds > case["rounds"]:
        why.append(f"轮数 {rounds} > {case['rounds']}")
    if case["text"]:
        mode = case.get("text_mode", "all")
        hits = [w for w in case["text"] if w in text]
        if (mode == "all" and len(hits) != len(case["text"])) or (mode == "any" and not hits):
            why.append(f"答案缺少关键词 {case['text']}")
    absent = [w for w in case.get("text_absent") or [] if w in text]
    if absent:
        why.append(f"答案不该出现 {absent}（没有依据的内容）")
    if end.get("reason") == "error":
        why.append("本轮以 error 结束")

    return {
        "case": case,
        "ok": not why,
        "why": "；".join(why),
        "rounds": rounds,
        "tools": used,
        "prompt": usage.get("prompt_tokens", 0),
        "completion": usage.get("completion_tokens", 0),
        "ttft": usage.get("ttft_ms", 0),
        "elapsed": end.get("elapsed_ms", 0),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prosperity Harness 金标集冒烟评测")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"后端地址（默认 {DEFAULT_URL}）")
    parser.add_argument("--only", action="append", help="只跑指定用例（可重复）")
    parser.add_argument("--skip", action="append", help="跳过指定用例（可重复）")
    ns = parser.parse_args(argv)

    cases = [c for c in CASES
             if (not ns.only or c["name"] in ns.only) and c["name"] not in (ns.skip or [])]
    if not cases:
        print("没有要跑的用例", file=sys.stderr)
        return 2

    rows: list[dict] = []
    try:
        with httpx.Client(timeout=None) as client:
            for case in cases:
                print(f"… {case['name']}", file=sys.stderr, flush=True)
                rows.append(run_case(client, ns.url.rstrip("/"), case))
    except httpx.ConnectError:
        print(f"连不上后端 {ns.url}：先在另一个终端起 uvicorn", file=sys.stderr)
        return 2

    print(f"\n{'用例':<11}{'结果':<6}{'轮数':>4}{'入token':>8}{'出token':>8}{'首字ms':>8}{'耗时ms':>8}  工具")
    for row in rows:
        case = row["case"]
        mark = "PASS" if row["ok"] else "FAIL"
        print(
            f"{case['name']:<11}{mark:<6}{row.get('rounds', 0):>4}"
            f"{row.get('prompt', 0):>8}{row.get('completion', 0):>8}"
            f"{row.get('ttft', 0):>8}{row.get('elapsed', 0):>8}  "
            f"{', '.join(row.get('tools') or []) or '-'}"
        )
        if not row["ok"]:
            print(f"{'':<11}└─ {row.get('why')}")

    passed = sum(1 for r in rows if r["ok"])
    print(f"\n{passed}/{len(rows)} 通过")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
