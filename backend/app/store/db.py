"""SQLite 会话存储：sessions / messages / runs 三表，够 M2 用，M3 再谈迁移。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id          TEXT PRIMARY KEY,
  title       TEXT NOT NULL DEFAULT '',
  model_id    TEXT NOT NULL DEFAULT '',
  created_at  REAL NOT NULL,
  updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  TEXT NOT NULL,
  role        TEXT NOT NULL,
  content     TEXT NOT NULL DEFAULT '',
  reasoning   TEXT NOT NULL DEFAULT '',
  model_id    TEXT NOT NULL DEFAULT '',
  created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS changes (
  id          TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL,
  run_id      TEXT NOT NULL DEFAULT '',
  call_id     TEXT NOT NULL DEFAULT '',
  path        TEXT NOT NULL,
  tool        TEXT NOT NULL DEFAULT '',
  before      TEXT NOT NULL DEFAULT '',
  after       TEXT NOT NULL DEFAULT '',
  created_new INTEGER NOT NULL DEFAULT 0,
  added       INTEGER NOT NULL DEFAULT 0,
  removed     INTEGER NOT NULL DEFAULT 0,
  created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_changes_session ON changes(session_id, created_at);
CREATE TABLE IF NOT EXISTS tool_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  TEXT NOT NULL,
  run_id      TEXT NOT NULL DEFAULT '',
  name        TEXT NOT NULL,
  args        TEXT NOT NULL DEFAULT '',
  result      TEXT NOT NULL DEFAULT '',
  ok          INTEGER NOT NULL DEFAULT 1,
  created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_logs_session ON tool_logs(session_id, id);
CREATE TABLE IF NOT EXISTS runs (
  id            TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL,
  model_id      TEXT NOT NULL,
  ttft_ms       INTEGER NOT NULL DEFAULT 0,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  finish_reason TEXT NOT NULL DEFAULT '',
  error         TEXT NOT NULL DEFAULT '',
  created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_summaries (
  session_id TEXT PRIMARY KEY,
  upto_id    INTEGER NOT NULL DEFAULT 0,
  content    TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
"""


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """老库补列。trace 是后加的字段，整表迁移没必要，缺了就 ALTER 一下。"""
        with self._lock:
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)")}
            if "trace" not in cols:
                self._conn.execute("ALTER TABLE messages ADD COLUMN trace TEXT NOT NULL DEFAULT ''")
            if "plan" not in cols:
                self._conn.execute("ALTER TABLE messages ADD COLUMN plan TEXT NOT NULL DEFAULT ''")
            self._conn.commit()

    # ── 会话 ──────────────────────────────────────────────
    def create_session(self, title: str, model_id: str) -> dict[str, Any]:
        now = time.time()
        sid = f"s_{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions(id,title,model_id,created_at,updated_at) VALUES(?,?,?,?,?)",
                (sid, title[:60] or "新会话", model_id, now, now),
            )
            self._conn.commit()
        return {"id": sid, "title": title[:60] or "新会话", "model_id": model_id,
                "created_at": now, "updated_at": now}

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) AS n "
                "FROM sessions s ORDER BY s.updated_at DESC LIMIT 200"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def delete_session(self, session_id: str) -> None:
        """删会话时把它的所有派生记录一起收掉。

        以前只删 messages/changes/sessions，runs（还有后来的 tool_logs）会留下孤儿行：
        界面看不见，但库会一直涨，统计口径也会虚高。
        """
        with self._lock:
            for table in ("messages", "changes", "tool_logs", "runs", "session_summaries"):
                self._conn.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self._conn.commit()

    def touch_session(self, session_id: str, title: str | None = None) -> None:
        with self._lock:
            if title:
                self._conn.execute(
                    "UPDATE sessions SET updated_at=?, title=? WHERE id=?",
                    (time.time(), title[:60], session_id),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id)
                )
            self._conn.commit()

    # ── 消息 ──────────────────────────────────────────────
    def add_message(self, session_id: str, role: str, content: str,
                    reasoning: str = "", model_id: str = "",
                    trace: str = "", plan: str = "") -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages(session_id,role,content,reasoning,model_id,trace,plan,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (session_id, role, content, reasoning, model_id, trace, plan, time.time()),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id)
            )
            self._conn.commit()
        return int(cur.lastrowid or 0)

    def messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,role,content,reasoning,model_id,trace,plan,created_at FROM messages "
                "WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw = item.get("trace") or ""
            try:
                item["trace"] = json.loads(raw) if raw else None
            except ValueError:
                item["trace"] = None       # 坏数据不该让整个会话打不开
            raw_plan = item.get("plan") or ""
            try:
                item["plan"] = json.loads(raw_plan) if raw_plan else None
            except ValueError:
                item["plan"] = None
            out.append(item)
        return out

    # ── 历史摘要（P1 自动压缩）────────────────────────────
    def get_summary(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM session_summaries WHERE session_id=?", (session_id,)
            ).fetchone()
        return dict(row) if row else None

    def save_summary(self, session_id: str, upto_id: int, content: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO session_summaries(session_id,upto_id,content,created_at) "
                "VALUES(?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
                "upto_id=excluded.upto_id, content=excluded.content, created_at=excluded.created_at",
                (session_id, upto_id, content, time.time()),
            )
            self._conn.commit()

    # ── 工具轨迹（跨轮次取证用）────────────────────────────
    def add_tool_log(self, session_id: str, run_id: str, name: str,
                     args: str = "", result: str = "", ok: bool = True) -> None:
        """记一条工具调用摘要。跨轮次重建上下文时回放，模型才不会
        「记得自己改过」却拿不出证据，或者反复重读同一个文件。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO tool_logs(session_id,run_id,name,args,result,ok,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (session_id, run_id, name, args[:400], result[:600],
                 1 if ok else 0, time.time()),
            )
            self._conn.commit()

    def tool_logs(self, session_id: str, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name,args,result,ok,created_at FROM tool_logs "
                "WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ── 文件改动（M3.9 的「改动可见」）──────────────────────
    def add_change(self, session_id: str, run_id: str, call_id: str, path: str, tool: str,
                   before: str, after: str, created: bool, added: int, removed: int) -> dict[str, Any]:
        cid = f"c_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO changes(id,session_id,run_id,call_id,path,tool,before,after,"
                "created_new,added,removed,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, session_id, run_id, call_id, path, tool, before, after,
                 1 if created else 0, added, removed, now),
            )
            self._conn.commit()
        return {"id": cid, "session_id": session_id, "path": path, "tool": tool,
                "added": added, "removed": removed, "created": created,
                "created_new": 1 if created else 0, "created_at": now,
                "call_id": call_id, "run_id": run_id}

    def list_changes(self, session_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """只回摘要：before/after 可能很大，列表里不带。"""
        limit = max(1, min(limit, 500))
        with self._lock:
            if session_id:
                rows = self._conn.execute(
                    "SELECT id,session_id,run_id,call_id,path,tool,created_new,added,removed,created_at "
                    "FROM changes WHERE session_id=? ORDER BY created_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id,session_id,run_id,call_id,path,tool,created_new,added,removed,created_at "
                    "FROM changes ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def changes_full(self, session_id: str, path: str | None = None) -> list[dict[str, Any]]:
        """按时间正序取整条记录（含 before/after），整组撤销要用。"""
        with self._lock:
            if path:
                rows = self._conn.execute(
                    "SELECT * FROM changes WHERE session_id=? AND path=? ORDER BY created_at, id",
                    (session_id, path),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM changes WHERE session_id=? ORDER BY created_at, id",
                    (session_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_change(self, change_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM changes WHERE id=?", (change_id,)).fetchone()
        return dict(row) if row else None

    # ── 运行记录（M4 的观测打底）────────────────────────────
    def add_run(self, session_id: str, model_id: str, ttft_ms: int, prompt_tokens: int,
                completion_tokens: int, finish_reason: str, error: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs(id,session_id,model_id,ttft_ms,prompt_tokens,completion_tokens,"
                "finish_reason,error,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (f"r_{uuid.uuid4().hex[:12]}", session_id, model_id, ttft_ms, prompt_tokens,
                 completion_tokens, finish_reason, error[:1000], time.time()),
            )
            self._conn.commit()

    def recent_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            s = self._conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
            m = self._conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
            r = self._conn.execute(
                "SELECT COUNT(*) c, COALESCE(AVG(ttft_ms),0) t FROM runs"
            ).fetchone()
        return {"sessions": s, "messages": m, "runs": r["c"], "avg_ttft_ms": round(r["t"], 1)}


_store: Store | None = None


def init_store(path: Path) -> Store:
    global _store
    if _store is None:
        _store = Store(path)
    return _store


def get_store() -> Store:
    if _store is None:
        from ..core.config import load_settings
        return init_store(load_settings().db_path)
    return _store


def dump(obj: Any) -> str:  # pragma: no cover
    return json.dumps(obj, ensure_ascii=False)
