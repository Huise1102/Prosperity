"""文件管理接口：给前端的工作区浏览 / 预览用。

只做**读**。写操作（保存、新建、重命名、删除）要跟设置里的「权限」联动，留给下一步，
这一层先把「看得到、看得懂、能引用进对话」做扎实。

约定：
- 路径一律相对工作区根，POSIX 形式；越界与黑名单由 `core/workspace` 拦。
- 目录是**懒加载**的：一次只回一层，前端展开时再要下一层，几万个文件的仓库也不会卡。
- 文本最多回 256KB，二进制只给 `kind`，图片/PDF 走 `/api/fs/raw` 直接流出去。
"""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from ..core import workspace

router = APIRouter()

MAX_TEXT_BYTES = 256_000        # 进预览的文本上限
MAX_ENTRIES = 500               # 单层目录最多回多少条
SEARCH_LIMIT = 80

TEXT_EXT = {
    ".md", ".markdown", ".txt", ".log", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".env", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs",
    ".cjs", ".css", ".scss", ".html", ".htm", ".xml", ".svg", ".sql", ".sh", ".ps1", ".bat",
    ".c", ".h", ".cpp", ".hpp", ".java", ".go", ".rs", ".rb", ".php", ".kt", ".swift", ".lua",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".avif"}
BINARY_EXT = {".pdf", ".zip", ".gz", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib", ".db",
              ".sqlite", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".apk"}

LANG_BY_EXT = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".jsx": "jsx",
    ".mjs": "javascript", ".cjs": "javascript", ".json": "json", ".yaml": "yaml", ".yml": "yaml",
    ".toml": "toml", ".md": "markdown", ".css": "css", ".html": "html", ".sh": "shell",
    ".ps1": "powershell", ".sql": "sql", ".go": "go", ".rs": "rust", ".java": "java",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".xml": "xml", ".csv": "csv", ".rb": "ruby",
    ".php": "php", ".kt": "kotlin", ".swift": "swift", ".lua": "lua",
}


def _fail(exc: Exception, status: int) -> HTTPException:
    return HTTPException(status_code=status, detail=str(exc))


def _entry(p: Path) -> dict:
    try:
        st = p.stat()
    except OSError:
        st = None
    is_dir = p.is_dir()
    return {
        "name": p.name,
        "path": workspace.display(p),
        "kind": "dir" if is_dir else "file",
        "size": 0 if is_dir else (st.st_size if st else 0),
        "mtime": int(st.st_mtime) if st else 0,
    }


@router.get("/fs/info")
def info() -> dict:
    """工作区是谁、在哪、能不能扫。"""
    root = workspace.root()
    return {
        "root": str(root),
        "name": root.name or str(root),
        "exists": root.is_dir(),
        "recent": workspace.recent(),
        "deny_dirs": sorted(workspace.DENY_DIRS),
        "max_text_bytes": MAX_TEXT_BYTES,
    }


@router.post("/fs/workspace")
def switch_workspace(payload: dict) -> dict:
    """切换工作区：换一个目录继续干活（工具、文件树、自动检查都跟着换）。

    只改「根」这一个状态：路径规则、黑名单、越界判断全部继续走 `core/workspace`，
    所以切换后不存在「旧工作区的路径还能读到」这种半切换状态。
    """
    raw = str(payload.get("path") or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="缺少 path")
    try:
        workspace.set_root(raw)
    except ValueError as exc:
        raise _fail(exc, 400) from None
    return info()


@router.get("/fs/tree")
def tree(path: str = "", show_hidden: bool = False) -> dict:
    """列一层目录。不传 path 就是工作区根。"""
    try:
        target = workspace.resolve_in_root(path)
    except ValueError as exc:
        raise _fail(exc, 400) from None
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在：{path or '.'}")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail=f"不是目录：{path}")

    dirs: list[dict] = []
    files: list[dict] = []
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        raise _fail(exc, 403) from None

    for item in entries:
        if workspace.is_blocked(item.name):
            continue
        if not show_hidden and workspace.is_hidden(item.name):
            continue
        try:
            row = _entry(item)
        except OSError:
            continue
        (dirs if row["kind"] == "dir" else files).append(row)

    dirs.sort(key=lambda r: r["name"].lower())
    files.sort(key=lambda r: r["name"].lower())
    merged = dirs + files
    return {
        "path": workspace.display(target),
        "entries": merged[:MAX_ENTRIES],
        "truncated": len(merged) > MAX_ENTRIES,
        "total": len(merged),
    }


def _classify(p: Path, size: int) -> str:
    ext = p.suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if size > MAX_TEXT_BYTES:
        return "too_big"
    if ext in BINARY_EXT:
        return "binary"
    return "text"


@router.get("/fs/file")
def file(path: str = Query(..., description="相对工作区根的文件路径")) -> dict:
    """读一个文件：文本回内容，图片/二进制只回元信息（内容走 /fs/raw）。"""
    try:
        target = workspace.resolve_in_root(path)
    except ValueError as exc:
        raise _fail(exc, 400) from None
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在：{path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"不是文件：{path}")

    size = target.stat().st_size
    kind = _classify(target, size)
    payload = {
        "path": workspace.display(target),
        "name": target.name,
        "size": size,
        "mtime": int(target.stat().st_mtime),
        "kind": kind,
        "language": LANG_BY_EXT.get(target.suffix.lower(), "text"),
    }
    if kind != "text":
        return payload

    raw = target.read_bytes()[:MAX_TEXT_BYTES]
    if b"\x00" in raw[:4096]:
        payload["kind"] = "binary"
        return payload
    text = raw.decode("utf-8", errors="replace")
    payload["content"] = text
    payload["truncated"] = size > len(raw)
    payload["lines"] = text.count("\n") + (0 if text.endswith("\n") else 1)
    return payload


@router.get("/fs/raw")
def raw(path: str = Query(...)) -> FileResponse:
    """原样流出（图片、PDF）：预览面板直接 img/iframe 引用。"""
    try:
        target = workspace.resolve_in_root(path)
    except ValueError as exc:
        raise _fail(exc, 400) from None
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在：{path}")
    if target.stat().st_size > 32 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件超过 32MB，不在预览里打开")
    media, _ = mimetypes.guess_type(target.name)
    return FileResponse(target, media_type=media or "application/octet-stream")


@router.get("/fs/search")
def search(q: str = "", limit: int = SEARCH_LIMIT) -> dict:
    """按文件名模糊搜（不走全文检索）。深度与条数都封顶。"""
    needle = (q or "").strip().lower()
    if len(needle) < 2:
        return {"query": needle, "results": [], "truncated": False}

    base = workspace.root()
    limit = max(1, min(limit, 200))
    hits: list[dict] = []
    truncated = False

    for dirpath, _dirnames, filenames in _walk(base):
        for name in filenames:
            if workspace.is_blocked(name) or workspace.is_hidden(name):
                continue
            if needle not in name.lower():
                continue
            p = Path(dirpath) / name
            hits.append(_entry(p))
            if len(hits) >= limit:
                truncated = True
                break
        if truncated:
            break

    hits.sort(key=lambda r: (len(r["path"]), r["path"]))
    return {"query": needle, "results": hits, "truncated": truncated}


def _walk(base: Path):
    """手写 BFS 而不是 os.walk：方便限制深度、跳过黑名单，顺带在出错时不停。"""
    max_depth = 6
    queue: list[tuple[Path, int]] = [(base, 0)]
    while queue:
        current, depth = queue.pop(0)
        try:
            names = os.listdir(current)
        except OSError:
            continue
        dirnames = [n for n in names if (current / n).is_dir()]
        filenames = [n for n in names if (current / n).is_file()]
        yield current, dirnames, filenames
        if depth >= max_depth:
            continue
        for d in sorted(dirnames):
            if workspace.is_blocked(d) or workspace.is_hidden(d):
                continue
            queue.append((current / d, depth + 1))
