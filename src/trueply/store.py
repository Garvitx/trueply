"""The SQLite database: LLM cache, call log and provider state."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_cache (
  key TEXT PRIMARY KEY, reply TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, day TEXT NOT NULL,
  job_id TEXT, task TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
  answered INTEGER NOT NULL, http_status INTEGER, prompt_tokens INTEGER,
  reply_tokens INTEGER, seconds REAL NOT NULL, note TEXT
);
CREATE INDEX IF NOT EXISTS llm_calls_job ON llm_calls (job_id);
CREATE INDEX IF NOT EXISTS llm_calls_day ON llm_calls (day);
CREATE TABLE IF NOT EXISTS llm_providers (
  identity TEXT PRIMARY KEY, paused_until REAL, paused_reason TEXT, learned TEXT NOT NULL DEFAULT '{}'
);
"""


class Store:
    """Opens a short connection per operation, so the CLI and web app can share the file."""

    def __init__(self, path: Path | str, now=time.time):
        self.path, self.now = str(path), now
        with self._db() as db:
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass  # another process is creating the same new file and sets this too
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    # Cache. Replies are stored with placeholders in them, never with personal details.

    def cached(self, key: str) -> Any | None:
        with self._db() as db:
            row = db.execute("SELECT reply FROM llm_cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row["reply"]) if row else None

    def cache(self, key: str, reply: Any) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO llm_cache VALUES (?, ?, ?)", (key, json.dumps(reply), self.now()))

    # Call log. "answered" means the model produced a reply, so the call used up quota.

    def log_call(self, *, job_id: str | None, task: str, provider: str, model: str, answered: bool,
                 http_status: int | None, prompt_tokens: int | None, reply_tokens: int | None,
                 seconds: float, note: str | None) -> None:
        at = self.now()
        with self._db() as db:
            db.execute(
                "INSERT INTO llm_calls (at, day, job_id, task, provider, model, answered, http_status,"
                " prompt_tokens, reply_tokens, seconds, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (at, _day(at), job_id, task, provider, model, int(answered), http_status,
                 prompt_tokens, reply_tokens, round(seconds, 3), note))

    def calls_for_job(self, job_id: str) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM llm_calls WHERE job_id = ? AND answered", (job_id,)).fetchone()[0]

    def calls_today(self) -> dict[str, int]:
        with self._db() as db:
            rows = db.execute("SELECT provider, COUNT(*) AS n FROM llm_calls WHERE day = ? AND answered"
                              " GROUP BY provider", (_day(self.now()),)).fetchall()
        return {row["provider"]: row["n"] for row in rows}

    # Provider state, keyed by server, model and key, so changing any of them starts fresh.

    def pause(self, identity: str, until: float, reason: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO llm_providers (identity, paused_until, paused_reason) VALUES (?, ?, ?)"
                       " ON CONFLICT (identity) DO UPDATE SET paused_until = excluded.paused_until,"
                       " paused_reason = excluded.paused_reason", (identity, until, reason))

    def resume(self, identity: str) -> None:
        with self._db() as db:
            db.execute("UPDATE llm_providers SET paused_until = NULL, paused_reason = NULL"
                       " WHERE identity = ? AND paused_until IS NOT NULL", (identity,))

    def paused(self, identity: str) -> tuple[float, str] | None:
        with self._db() as db:
            row = db.execute("SELECT paused_until, paused_reason FROM llm_providers WHERE identity = ?",
                             (identity,)).fetchone()
        if row and row["paused_until"] and row["paused_until"] > self.now():
            return row["paused_until"], row["paused_reason"]
        return None

    def learned(self, identity: str) -> dict[str, Any]:
        with self._db() as db:
            row = db.execute("SELECT learned FROM llm_providers WHERE identity = ?", (identity,)).fetchone()
        return json.loads(row["learned"]) if row else {}

    def learn(self, identity: str, learned: dict[str, Any]) -> None:
        with self._db() as db:
            db.execute("INSERT INTO llm_providers (identity, learned) VALUES (?, ?)"
                       " ON CONFLICT (identity) DO UPDATE SET learned = excluded.learned",
                       (identity, json.dumps(learned)))


def _day(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d")
