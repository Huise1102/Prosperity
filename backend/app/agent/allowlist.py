"""命令与 MCP 工具的免审批白名单。

文件是工作区 `.harness/allow.json`，两种写法都认：

```json
["python -m pytest"]
{"commands": ["python -m pytest"], "tools": ["mcp__demo__echo", "/^mcp__demo__.*$/"]}
```

设计取舍：
- **只有工作区声明**：不放环境变量——安全边界该由仓库自己写清楚，
  不该被启动 shell 的环境偷偷改掉。
- **整条命令命中**：前缀项要求「完全相同」或「前缀 + 空格」；正则项必须 fullmatch。
  这样 `python -m pytest` 放行，但 `pytest; rm -rf /` 不会被一并放行。
- **带控制符一律不放行**：`&&`、`||`、`|`、`;`、`<`、`>`、反引号、`$(`、换行——
  免审批只覆盖「一条简单命令」，组合命令仍然要人看一眼。
- **工具名单只认精确名或正则**：MCP 工具没有参数可校验，所以不提供前缀匹配，
  免得一条 `mcp__` 把整个 server 的工具全放过去。
- **只影响审批**：只读权限下 `run_shell` 与 MCP 工具本来就被 `tools.call` 拒掉，这里不做第二套权限。
"""

from __future__ import annotations

import json
import re

from ..core import workspace

CONFIG_REL = ".harness/allow.json"
# shell 控制符：出现任意一个就退回人工审批
_CONTROL = re.compile(r"(&&|\|\||[|;<>`]|\$\(|\r|\n)")


def _is_regex(pat: str) -> bool:
    return len(pat) > 2 and pat.startswith("/") and pat.endswith("/")


def _config() -> dict[str, list[str]]:
    """读取配置；旧式「纯数组」按 commands 处理，文件缺失或格式不对都返回空。"""
    path = workspace.root() / CONFIG_REL
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(raw, list):
        raw = {"commands": raw}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[str]] = {}
    for key in ("commands", "tools"):
        value = raw.get(key)
        if isinstance(value, list):
            items = [str(x).strip() for x in value if str(x).strip()]
            if items:
                out[key] = items
    return out


def patterns() -> list[str]:
    """命令白名单条目（= 全部走审批时为空的语义）。"""
    return _config().get("commands", [])


def matches(command: str) -> bool:
    """整条命令是否命中白名单（命中即免审批）。"""
    raw = str(command or "")
    if not raw.strip() or _CONTROL.search(raw):
        return False
    cmd = " ".join(raw.split())
    for pat in patterns():
        if _is_regex(pat):
            try:
                if re.fullmatch(pat[1:-1], cmd):
                    return True
            except re.error:
                continue
            continue
        if cmd == pat or cmd.startswith(pat + " "):
            return True
    return False


def tool_allowed(name: str) -> bool:
    """MCP 工具是否在免审批名单里（精确名或正则 fullmatch，不支持前缀）。"""
    tool = str(name or "").strip()
    if not tool:
        return False
    for pat in _config().get("tools", []):
        if _is_regex(pat):
            try:
                if re.fullmatch(pat[1:-1], tool):
                    return True
            except re.error:
                continue
            continue
        if tool == pat:
            return True
    return False
