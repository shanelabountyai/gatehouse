"""SQLite storage: one file, or `:memory:`. The `events` table is the audit log; the other tables are the
working state, always written in the same transaction as the event that explains them."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq        INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    type       TEXT NOT NULL,
    action_id  TEXT,
    body       TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;

CREATE TABLE IF NOT EXISTS policies (
    digest      TEXT PRIMARY KEY,
    version     TEXT NOT NULL UNIQUE,
    body        TEXT NOT NULL,
    loaded_seq  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS actions (
    action_id        TEXT PRIMARY KEY,
    idempotency_key  TEXT NOT NULL UNIQUE,
    agent            TEXT NOT NULL,
    tool             TEXT NOT NULL,
    action           TEXT NOT NULL,
    effect           TEXT NOT NULL,
    payload          TEXT NOT NULL,
    action_hash      TEXT NOT NULL,
    policy_version   TEXT NOT NULL,
    policy_digest    TEXT NOT NULL,
    outcome          TEXT NOT NULL,
    rule_id          TEXT NOT NULL,
    reason           TEXT NOT NULL,
    state            TEXT NOT NULL,
    proposed_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    request_id     TEXT PRIMARY KEY,
    action_id      TEXT NOT NULL UNIQUE REFERENCES actions(action_id),
    action_hash    TEXT NOT NULL,
    policy_digest  TEXT NOT NULL,
    requested_by   TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    status         TEXT NOT NULL,
    decided_by     TEXT,
    decided_at     TEXT,
    note           TEXT,
    consumed_at    TEXT
);

CREATE TABLE IF NOT EXISTS executions (
    idempotency_key  TEXT PRIMARY KEY,
    action_id        TEXT NOT NULL REFERENCES actions(action_id),
    state            TEXT NOT NULL,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    result           TEXT
);
"""


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open the database and make sure the schema exists. Autocommit off the engine's own transactions."""
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn
