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
"""


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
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
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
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
                    reasoning: str = "", model_id: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages(session_id,role,content,reasoning,model_id,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (session_id, role, content, reasoning, model_id, time.time()),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id)
            )
            self._conn.commit()

    def messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role,content,reasoning,model_id,created_at FROM messages "
                "WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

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
