"""The audit log: append-only and hash-chained.

Each event's hash covers its own seq, timestamp, type, action id and body text, plus the previous event's hash.
Change any stored row and either that row's hash no longer matches, or the next row's link to it breaks.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from gatehouse.canonical import canonical, sha256_hex
from gatehouse.errors import ClockError

GENESIS = "0" * 64

EVENT_TYPES = (
    "policy.loaded",
    "action.proposed", "decision.recorded", "proposal.repeated",
    "hold.created", "approval.granted", "approval.denied", "approval.refused", "hold.expired", "authority.voided",
    "execution.refused", "execution.blocked", "execution.started", "execution.succeeded", "execution.failed",
    "execution.reconciled", "execution.abandoned",
)


def event_hash(seq: int, ts: str, type_: str, action_id: str | None, body_text: str, prev_hash: str) -> str:
    return sha256_hex(canonical([seq, ts, type_, action_id, body_text, prev_hash]))


def append(conn: sqlite3.Connection, *, ts: str, type_: str, action_id: str | None, body: dict[str, Any]) -> int:
    """Append one event. Call inside a transaction. Returns its seq."""
    if type_ not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type_}")
    last = conn.execute("SELECT seq, ts, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
    if last and ts < last["ts"]:
        raise ClockError(f"`now` ({ts}) is earlier than the last event in the log ({last['ts']})")
    text = canonical(body)
    conn.execute("INSERT INTO events (seq, ts, type, action_id, body, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                 (seq, ts, type_, action_id, text, prev, event_hash(seq, ts, type_, action_id, text, prev)))
    return seq


@dataclass(frozen=True)
class Problem:
    seq: int | None
    kind: str
    detail: str

    def __str__(self) -> str:
        where = f"event {self.seq}" if self.seq is not None else "log"
        return f"{where}: {self.kind}: {self.detail}"


def read_events(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT seq, ts, type, action_id, body, prev_hash, hash FROM events ORDER BY seq").fetchall()


def head(conn: sqlite3.Connection) -> tuple[int, str]:
    """(number of the last event, its hash). Keep a copy outside the database to detect a cut-off tail."""
    last = conn.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    return (last["seq"], last["hash"]) if last else (0, GENESIS)


def verify_chain(rows: list[sqlite3.Row]) -> list[Problem]:
    """Check numbering, links, hashes, time order and that each body is JSON. Names every bad row."""
    problems: list[Problem] = []
    prev_hash, prev_seq, prev_ts = GENESIS, 0, ""
    for row in rows:
        seq = row["seq"]
        if seq != prev_seq + 1:
            problems.append(Problem(seq, "sequence_gap", f"expected event {prev_seq + 1}, found {seq}: "
                                                         f"one or more events were removed or renumbered"))
        if row["prev_hash"] != prev_hash:
            problems.append(Problem(seq, "broken_link", f"does not link to the event before it: an event at or "
                                                        f"before {seq - 1} was changed, removed or inserted"))
        if event_hash(seq, row["ts"], row["type"], row["action_id"], row["body"], row["prev_hash"]) != row["hash"]:
            problems.append(Problem(seq, "hash_mismatch", "the row's contents do not match its hash: it was changed"))
        if row["ts"] < prev_ts:
            problems.append(Problem(seq, "time_reversed", f"timestamp {row['ts']} is earlier than event {prev_seq}"))
        try:
            if not isinstance(json.loads(row["body"]), dict):
                raise ValueError
        except ValueError:
            problems.append(Problem(seq, "bad_body", "the body is not a JSON object"))
        prev_hash, prev_seq, prev_ts = row["hash"], seq, row["ts"]
    return problems
