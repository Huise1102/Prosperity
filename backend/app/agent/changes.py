"""文件改动：写盘前快照、算行级 diff、落库。

为什么存 before/after 而不是直接存 diff 文本：
- diff 可以随时按需要重算（想换上下文行数、换算法都行），存盘只存事实；
- 将来要做「撤销这次改动」时，before 就是现成的回滚内容。

体积控制：单侧最多存 60KB，超出截断并在 diff 里标注——GUI 里看 60KB 的 diff 已经没意义了。
"""

from __future__ import annotations

import difflib

from ..store.db import get_store

STORE_CAP = 60_000      # 单侧入库上限（字符）
DIFF_CAP = 200_000      # 接口返回的 diff 上限


def _clip(text: str) -> str:
    if len(text) <= STORE_CAP:
        return text
    return text[:STORE_CAP] + "\n…（内容过长，已截断）\n"


def unified(before: str, after: str, path: str, context: int = 3) -> str:
    """标准 unified diff；新建文件时 before 为空、整段都是 + 行。"""
    # 不用 keepends：行尾留着会让 lineterm="" 拼出双换行
    a = before.replace("\r\n", "\n").splitlines()
    b = after.replace("\r\n", "\n").splitlines()
    lines = list(
        difflib.unified_diff(
            a, b,
            fromfile=f"a/{path}" if before else "/dev/null",
            tofile=f"b/{path}",
            n=context,
            lineterm="",
        )
    )
    text = "\n".join(lines)
    if len(text) > DIFF_CAP:
        text = text[:DIFF_CAP] + "\n…（diff 过长，已截断）"
    return text


def counts(before: str, after: str) -> tuple[int, int]:
    """(新增行, 删除行)，只数内容行，不数 +++/---/@@。"""
    added = removed = 0
    for line in difflib.unified_diff(
        before.replace("\r\n", "\n").splitlines(),
        after.replace("\r\n", "\n").splitlines(),
        n=0,
        lineterm="",
    ):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def record(
    *,
    session_id: str,
    run_id: str,
    call_id: str,
    path: str,
    tool: str,
    before: str,
    after: str,
    created: bool,
) -> dict:
    """落一条改动记录，返回摘要（给 SSE 的 change 事件用）。

    before 与 after 完全相同的不算改动：既不该入库，也不该让前端弹一张
    「+0 −0」的完成卡片——否则模型很容易把「没改」说成「已改」。
    """
    if before == after:
        raise ValueError("before 与 after 完全相同，这不是一次有效改动")
    added, removed = counts(before, after)
    summary = get_store().add_change(
        session_id=session_id,
        run_id=run_id,
        call_id=call_id,
        path=path,
        tool=tool,
        before=_clip(before),
        after=_clip(after),
        created=created,
        added=added,
        removed=removed,
    )
    summary["created"] = created
    return summary
