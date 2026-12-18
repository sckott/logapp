"""SQLite storage for structured log entries.

``log_time`` is stored as UTC epoch seconds, so
the dashboard can compute ages with plain arithmetic and never has to guess
at time zones.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS log_entries (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    log_time REAL NOT NULL,
    log      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_log_entries_log_time ON log_entries (log_time);
"""


class LogStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._write_lock = threading.Lock()
        # One long-lived connection for writes (shared across threads behind
        # a lock). Reads open their own short-lived connection, so a slow
        # dashboard query never blocks the request path.
        self._writer = sqlite3.connect(self.path, check_same_thread=False)
        self._writer.execute("PRAGMA journal_mode=WAL")
        self._writer.execute("PRAGMA synchronous=NORMAL")
        self._writer.executescript(SCHEMA)
        self._writer.commit()

    def write(self, entry: dict[str, Any], log_time: float | None = None) -> None:
        self.write_many([(log_time if log_time is not None else time.time(), entry)])

    def write_many(self, rows: Iterable[tuple[float, dict[str, Any]]]) -> None:
        data = [(ts, json.dumps(entry, separators=(",", ":"))) for ts, entry in rows]
        with self._write_lock:
            self._writer.executemany(
                "INSERT INTO log_entries (log_time, log) VALUES (?, ?)", data
            )
            self._writer.commit()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[tuple]:
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            return conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()

    def prune(self, keep_days: float) -> int:
        """Delete entries older than ``keep_days``. Returns rows removed."""
        cutoff = time.time() - keep_days * 86400
        with self._write_lock:
            cur = self._writer.execute(
                "DELETE FROM log_entries WHERE log_time < ?", (cutoff,)
            )
            self._writer.commit()
            return cur.rowcount

    def clear(self) -> None:
        with self._write_lock:
            self._writer.execute("DELETE FROM log_entries")
            self._writer.commit()

    def close(self) -> None:
        with self._write_lock:
            self._writer.close()
