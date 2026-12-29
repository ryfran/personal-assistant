"""
SQLite storage for one assistant instance.

Design notes
------------
* Every query uses parameter binding (`?`) - never string formatting - so
  text from a user or from the language model can't inject SQL.
* The schema is versioned. `MIGRATIONS` is an append-only list; when the
  master codebase ships a schema change, it adds a migration and every
  instance upgrades itself on next start without losing data.
* A single connection is shared across threads (web server + scheduler),
  guarded by a re-entrant lock.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# Each entry is a list of SQL statements. Index + 1 == schema version.
# NEVER edit an existing entry; only append new ones.
MIGRATIONS: list[list[str]] = [
    # v1 - initial schema
    [
        """CREATE TABLE meta (
               key   TEXT PRIMARY KEY,
               value TEXT NOT NULL
           )""",
        # Sections of the daily reminder. `config` is per-type JSON settings.
        """CREATE TABLE sections (
               key      TEXT PRIMARY KEY,
               type     TEXT NOT NULL,
               title    TEXT NOT NULL,
               position INTEGER NOT NULL,
               enabled  INTEGER NOT NULL DEFAULT 1,
               config   TEXT NOT NULL DEFAULT '{}'
           )""",
        # Professional-networking contacts.
        """CREATE TABLE connections (
               id             INTEGER PRIMARY KEY AUTOINCREMENT,
               name           TEXT NOT NULL UNIQUE COLLATE NOCASE,
               contact_info   TEXT,
               notes          TEXT,
               frequency_days INTEGER NOT NULL DEFAULT 30,
               priority       INTEGER NOT NULL DEFAULT 2,
               last_contacted TEXT,
               created_at     TEXT NOT NULL,
               active         INTEGER NOT NULL DEFAULT 1
           )""",
        """CREATE TABLE contact_log (
               id            INTEGER PRIMARY KEY AUTOINCREMENT,
               connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
               contacted_on  TEXT NOT NULL,
               note          TEXT
           )""",
        # What each daily reminder suggested, so a reply like "done 2"
        # can be mapped back to the right connection.
        """CREATE TABLE prompts (
               id          INTEGER PRIMARY KEY AUTOINCREMENT,
               sent_on     TEXT NOT NULL,
               section_key TEXT NOT NULL,
               item_number INTEGER NOT NULL,
               ref_id      INTEGER NOT NULL
           )""",
        # Generic item storage for list-like sections (quotes, goals, ...).
        """CREATE TABLE list_items (
               id          INTEGER PRIMARY KEY AUTOINCREMENT,
               section_key TEXT NOT NULL,
               text        TEXT NOT NULL,
               attribution TEXT,
               created_at  TEXT NOT NULL,
               last_shown  TEXT,
               active      INTEGER NOT NULL DEFAULT 1
           )""",
        "CREATE INDEX idx_list_items_section ON list_items(section_key, active)",
        # Every text in and out.
        """CREATE TABLE messages (
               id         INTEGER PRIMARY KEY AUTOINCREMENT,
               direction  TEXT NOT NULL CHECK (direction IN ('in', 'out')),
               kind       TEXT NOT NULL,
               body       TEXT NOT NULL,
               created_at TEXT NOT NULL
           )""",
        # Every change made to the instance (who/what/when). Used for the
        # agent's responses and for anonymised feedback to the master codebase.
        """CREATE TABLE change_log (
               id         INTEGER PRIMARY KEY AUTOINCREMENT,
               created_at TEXT NOT NULL,
               source     TEXT NOT NULL,
               action     TEXT NOT NULL,
               detail     TEXT NOT NULL DEFAULT '{}'
           )""",
        # Things the user asked for that the app could not yet do.
        """CREATE TABLE feature_requests (
               id         INTEGER PRIMARY KEY AUTOINCREMENT,
               created_at TEXT NOT NULL,
               request    TEXT NOT NULL,
               status     TEXT NOT NULL DEFAULT 'open'
           )""",
    ],
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thin, thread-safe wrapper around a SQLite connection."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self.migrate()

    # ------------------------------------------------------------------ core
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run several statements atomically: all succeed or none apply."""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self.transaction() as conn:
            return conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------ migrations
    @property
    def schema_version(self) -> int:
        with self._lock:
            return self._conn.execute("PRAGMA user_version").fetchone()[0]

    def migrate(self) -> None:
        """Apply any migrations this database hasn't seen yet."""
        with self._lock:
            current = self.schema_version
            for version, statements in enumerate(MIGRATIONS, start=1):
                if version <= current:
                    continue
                with self.transaction() as conn:
                    for stmt in statements:
                        conn.execute(stmt)
                    # PRAGMA can't take bound parameters; `version` is an int we control.
                    conn.execute(f"PRAGMA user_version = {int(version)}")

    # ------------------------------------------------------------ meta (k/v)
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # ------------------------------------------------------------- logging
    def log_message(self, direction: str, kind: str, body: str) -> None:
        self.execute(
            "INSERT INTO messages(direction, kind, body, created_at) VALUES(?, ?, ?, ?)",
            (direction, kind, body, utc_now_iso()),
        )

    def recent_messages(self, limit: int = 10) -> list[sqlite3.Row]:
        rows = self.query(
            "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)
        )
        return list(reversed(rows))

    def log_change(self, source: str, action: str, detail: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO change_log(created_at, source, action, detail) VALUES(?, ?, ?, ?)",
            (utc_now_iso(), source, action, json.dumps(detail, sort_keys=True)),
        )
