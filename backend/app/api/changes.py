"""改动记录接口：会话改过哪些文件、某个改动的完整 diff。

这是「harness 不只是聊天」的第二块地基：模型动了文件，你得能一眼看出动了什么，
而且这些记录要能回看——所以存在 `changes` 表里，而不是只活在这次 SSE 里。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..agent import changes as change_log
from ..core import workspace
from ..store.db import get_store

router = APIRouter()


def _summary(row: dict) -> dict:
    return {
        "id": row["id"],
        "path": row["path"],
        "tool": row["tool"],
        "added": row["added"],
        "removed": row["removed"],
        # add_change 返回的是 created 布尔，list_changes 返回的是 created_new 整数
        "created": bool(row.get("created_new", row.get("created", 0))),
        "created_at": row["created_at"],
        "call_id": row["call_id"],
        "run_id": row["run_id"],
        "session_id": row["session_id"],
    }


@router.get("/changes")
def list_changes(session_id: str = "", limit: int = 200) -> dict:
    rows = get_store().list_changes(session_id or None, limit)
    return {"changes": [_summary(r) for r in rows]}


@router.get("/changes/grouped")
def grouped(session_id: str = "", limit: int = 500) -> dict:
    """按文件聚合：同一文件改十次也只占一条，展开才看时间线。

    聚合在前端做也可以，但顺序（最后一次改动时间）与合计（+A −R）都依赖全量数据，
    这里一次算好更省事，也避免前端每切一次会话就自己排序。
    """
    rows = get_store().list_changes(session_id or None, limit)
    files: dict[str, dict] = {}
    for row in reversed(rows):                      # 由旧到新，保证组内顺序稳定
        item = files.setdefault(
            row["path"],
            {
                "path": row["path"],
                "count": 0,
                "added": 0,
                "removed": 0,
                "created": False,
                "last_at": 0,
                "changes": [],
            },
        )
        item["count"] += 1
        item["added"] += row["added"]
        item["removed"] += row["removed"]
        item["created"] = item["created"] or bool(row["created_new"])
        item["last_at"] = max(item["last_at"], row["created_at"])
        item["changes"].append(_summary(row))

    ordered = sorted(files.values(), key=lambda f: f["last_at"], reverse=True)
    return {"files": ordered, "total": len(rows)}


@router.get("/changes/{change_id}")
def get_change(change_id: str) -> dict:
    row = get_store().get_change(change_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"没有这条改动：{change_id}")
    before = row["before"]
    after = row["after"]
    payload = _summary(row)
    payload["diff"] = change_log.unified(before, after, row["path"])
    payload["before_bytes"] = len(before.encode("utf-8"))
    payload["after_bytes"] = len(after.encode("utf-8"))
    payload["truncated"] = "已截断" in before or "已截断" in after
    return payload


def _conflict(reason: str) -> HTTPException:
    return HTTPException(status_code=409, detail=reason)


@router.post("/changes/{change_id}/revert")
def revert(change_id: str) -> dict:
    """把这次改动撤回去。

    只在不冲突时动手：磁盘上的内容必须还等于这次改动写下的 `after`，
    否则说明文件后来又被改过（可能是下一轮对话），这时候「撤销」会把别人的改动一起冲掉——
    宁可报错让用户自己决定。撤销本身也记一条改动，所以能再撤回来。
    """
    store = get_store()
    row = store.get_change(change_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"没有这条改动：{change_id}")

    before, after = row["before"], row["after"]
    if "已截断" in before or "已截断" in after:
        raise _conflict("这次改动的内容太大，入库时被截断，无法安全回滚")

    try:
        target = workspace.resolve_in_root(row["path"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    current = (
        target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else None
    )

    if row["created_new"]:
        if current is None:
            raise _conflict("文件已经不在了，没什么可撤销")
        if current != after:
            raise _conflict("文件后来又被改过，拒绝撤销（会冲掉后面的改动）")
        target.unlink()
        action = "deleted"
    else:
        if current is None:
            raise _conflict("文件已被删除，拒绝撤销")
        if current != after:
            raise _conflict("文件后来又被改过，拒绝撤销（会冲掉后面的改动）")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(before.encode("utf-8"))
        action = "wrote"

    new_row = store.add_change(
        session_id=row["session_id"],
        run_id=row["run_id"],
        call_id=row["call_id"],
        path=row["path"],
        tool="revert",
        before=current or "",
        after=before,
        created=False,
        added=change_log.counts(current or "", before)[0],
        removed=change_log.counts(current or "", before)[1],
    )
    return {"ok": True, "action": action, "path": row["path"], "change": _summary(new_row)}


def _revert_group(store, session_id: str, path: str, rows: list[dict]) -> dict:
    """把一个文件的多次改动整体回退到最早那份内容。

    比逐条倒着撤更稳：只校验一次「磁盘内容 == 最后一次改完的样子」，
    然后一次性写回最早那次的 before。中间那些改动本来就不需要逐条重放。
    """
    oldest, newest = rows[0], rows[-1]
    # 最后一笔就是回滚，说明这组已经撤过了；再撤一次会把「撤销」本身又撤回来（来回打转）
    if newest["tool"] == "revert":
        return {"path": path, "ok": False, "reason": "这组已经撤销过"}
    if any("已截断" in r["before"] or "已截断" in r["after"] for r in rows):
        return {"path": path, "ok": False, "reason": "有改动内容过大被截断，无法安全回滚"}

    try:
        target = workspace.resolve_in_root(path)
    except ValueError as exc:
        return {"path": path, "ok": False, "reason": str(exc)}

    current = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else None

    if current != newest["after"]:
        return {
            "path": path,
            "ok": False,
            "reason": "文件已经不是最后一次改完的样子（可能被别处改过）",
        }

    if oldest["created_new"]:
        target.unlink()
        action = "deleted"
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(oldest["before"].encode("utf-8"))
        action = "wrote"

    added, removed = change_log.counts(current or "", oldest["before"])
    new_row = store.add_change(
        session_id=session_id,
        run_id=newest["run_id"],
        call_id=newest["call_id"],
        path=path,
        tool="revert",
        before=current or "",
        after=oldest["before"],
        created=False,
        added=added,
        removed=removed,
    )
    return {"path": path, "ok": True, "action": action, "change": _summary(new_row)}


def _revert_scope(session_id: str, path: str | None) -> dict:
    store = get_store()
    rows = store.changes_full(session_id, path)
    if not rows:
        raise HTTPException(status_code=404, detail="这个会话没有可撤销的改动")

    by_path: dict[str, list[dict]] = {}
    for row in rows:
        by_path.setdefault(row["path"], []).append(row)

    reverted, skipped = [], []
    for file_path, group in by_path.items():
        # 已经撤销过的组（最后一条就是 revert 且内容为空）跳过，避免重复记录
        result = _revert_group(store, session_id, file_path, group)
        (reverted if result["ok"] else skipped).append(result)
    return {
        "reverted": [r for r in reverted if r["ok"]],
        "skipped": [r for r in skipped if not r["ok"]],
        "files": len(by_path),
    }


@router.post("/changes/revert-file")
def revert_file(session_id: str, path: str) -> dict:
    if not session_id:
        raise HTTPException(status_code=400, detail="必须带 session_id")
    return _revert_scope(session_id, path)


@router.post("/changes/revert-all")
def revert_all(session_id: str) -> dict:
    if not session_id:
        raise HTTPException(status_code=400, detail="必须带 session_id")
    return _revert_scope(session_id, None)
