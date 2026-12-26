"""SQLite connection management, schema initialization, and atomic transactions."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.config.settings import settings

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def _configure_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def get_connection() -> sqlite3.Connection:
    """Open a configured SQLite connection."""
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(settings.database_path), timeout=15.0, isolation_level=None)
    return _configure_connection(conn)


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    """Read/write connection context (auto-closed)."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def atomic_transaction(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    """Execute related writes inside an atomic BEGIN IMMEDIATE transaction.

    Rolls back cleanly on any exception so callers never announce partial writes.
    """
    owns_conn = conn is None
    active = conn if conn is not None else get_connection()
    try:
        active.execute("BEGIN IMMEDIATE")
        yield active
        active.execute("COMMIT")
    except Exception:
        if active.in_transaction:
            active.execute("ROLLBACK")
        raise
    finally:
        if owns_conn:
            active.close()


def _run_migrations(conn: sqlite3.Connection) -> None:
    """Apply additive, idempotent schema migrations without dropping or resetting existing data."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed')),
            completed_at TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (business_id) REFERENCES businesses(id) ON DELETE CASCADE
        )
        """
    )
    existing_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
    }
    additive_cols = {
        "description": "TEXT DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'pending'",
        "completed_at": "TEXT",
        "created_at": "TEXT NOT NULL DEFAULT ''",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    }
    for col, ddl in additive_cols.items():
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_business_status ON tasks(business_id, status)")


def init_db() -> None:
    """Create tables and indexes idempotently and apply additive migrations."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with db_session() as conn:
        conn.executescript(schema_sql)
        _run_migrations(conn)
