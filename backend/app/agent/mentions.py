"""@ 引用：把输入里的 `@相对路径` 展开成文件内容，作为上下文注入。

为什么不丢给工具去读：模型并不知道你指的是哪个文件，让它自己 `read_file` 会多一轮往返，
而且遇到同名文件（README.md / main.py）容易读错。这里在发请求前把内容塞进 system，
模型第一轮就能看到，且不进会话历史（刷新后不回放，避免上下文越滚越大）。

限制（都是为了防止一条消息把上下文炸掉）：
- 最多 5 个文件，单文件 24KB，合计 48KB；
- 超过单文件上限的大文件不注入正文，只留提示，让模型用 read_file 分段读取；
- 只在工作区内解析，`.env` / `.venv` 这类由 `core/workspace` 拦；
- 路径不存在的直接跳过，不报错——用户很可能只是在说 "@某人"。
"""

from __future__ import annotations

import re
from pathlib import Path

from ..core import workspace

MAX_FILES = 5
MAX_PER_FILE = 24_000
MAX_TOTAL = 48_000

# @后的路径：允许中英文、点、斜杠、连字符；遇到空白或标点就断
TOKEN = re.compile(r"@([^\s@,，。；;:：!！?？'\"()（）\[\]{}<>]+)")

LANG_BY_EXT = {
    ".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "js", ".json": "json",
    ".yaml": "yaml", ".yml": "yaml", ".md": "markdown", ".css": "css", ".html": "html",
    ".sh": "bash", ".ps1": "powershell", ".toml": "toml", ".sql": "sql",
}


def _lang(name: str) -> str:
    if "." not in name:
        return ""
    return LANG_BY_EXT.get("." + name.rsplit(".", 1)[-1].lower(), "")


def referenced(text: str) -> list[str]:
    """按出现顺序取出候选路径（去重，最多 MAX_FILES 个）。"""
    seen: list[str] = []
    for match in TOKEN.finditer(text or ""):
        raw = match.group(1).strip().strip("`'\"")
        if not raw or raw in seen:
            continue
        seen.append(raw)
        if len(seen) >= MAX_FILES:
            break
    return seen


def _resolve(raw: str) -> Path | None:
    """把 `@` 后的字面量落成真实文件。

    先按原样解析；解析不到再按「最长可命中前缀」切一刀——
    `@harness方案.md看一下这个` 这种后面直接粘中文的写法（前端空格规则漏掉的情况）
    也应该能定位到 `harness方案.md`，而不是静默丢给模型一句「请提供文件内容」。
    """
    try:
        target = workspace.resolve_in_root(raw)
    except ValueError:
        return None
    if target.is_file():
        return target

    if len(raw) > 200:
        return None
    for cut in range(len(raw) - 1, 2, -1):
        head = raw[:cut]
        if "." not in head:
            continue
        try:
            cand = workspace.resolve_in_root(head)
        except ValueError:
            continue
        if cand.is_file():
            return cand
    return None


def build(text: str) -> tuple[str, list[str]]:
    """返回 (注入块, 实际读到的文件列表)。没有可用文件时块为空字符串。"""
    parts: list[str] = []
    used: list[str] = []
    total = 0

    for raw in referenced(text):
        target = _resolve(raw)
        if target is None:
            continue
        try:
            size = target.stat().st_size
        except OSError:
            continue
        rel = workspace.display(target)

        # 大文件不整份注入：避免一条消息就吃掉整个上下文窗口
        if size > MAX_PER_FILE:
            chunk = (
                f"### {rel}（{size} 字节，文件较大，未注入正文）\n"
                "⚠ 这个文件太大，不能整份注入。修改前必须用 read_file 分段读取"
                "（可带 offset/limit）确认原文，不要凭猜测修改。"
            )
        else:
            try:
                with target.open("rb") as fh:
                    blob = fh.read()
            except OSError:
                continue
            if b"\x00" in blob[:2048]:
                continue
            body = blob.decode("utf-8", errors="replace").replace("\r\n", "\n")
            chunk = "\n".join(
                [
                    f"### {rel}（{size} 字节，完整）",
                    f"```{_lang(rel)}",
                    body.rstrip("\n"),
                    "```",
                ]
            )

        if total + len(chunk) > MAX_TOTAL:
            break
        total += len(chunk)
        used.append(rel)
        parts.append(chunk)

    if not parts:
        return "", []

    header = (
        "用户用 @ 引用了工作区里的以下文件，内容已附在下面。"
        "回答时优先依据这些内容，不要凭记忆猜；需要看别的文件再用 read_file 工具。\n"
        "标注「文件较大，未注入正文」的，必须先 read_file 分段读取再修改。\n\n"
    )
    return header + "\n\n".join(parts), used
