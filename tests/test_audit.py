"""P1-4: the audit trail. INV-11 append-only, hash-chained, atomic. INV-12 replay rebuilds and names tampering."""

from __future__ import annotations

import json
import sqlite3

import pytest

from gatehouse import audit, fixtures
from gatehouse.canonical import canonical
from gatehouse.engine import Gatehouse
from gatehouse.errors import SimulatedCrash
from gatehouse.replay import replay

from .conftest import DANA, LUIS, at, event_types, scenario_action


@pytest.fixture
def busy(gate, fake):
    """A log with one of everything: allow+run, hold+approve+run, hold+deny, hold+expire, deny, refusals."""
    note = scenario_action("g2-triage-note")
    gate.propose(note, at(1))
    gate.execute(note, fake, at(2))
    refund = scenario_action("refund-large")
    p = gate.propose(refund, at(3))
    gate.execute(refund, fake, at(4))              # refused: awaiting approval
    gate.approve(p.request_id, "g4-intake-desk", at(5))  # refused: self-approval
    gate.approve(p.request_id, DANA, at(6))
    gate.execute(refund, fake, at(7))
    gate.execute(refund, fake, at(8))              # blocked: already done
    many = scenario_action("g4-follow-up-two-recipients")
    q = gate.propose(many, at(9))
    gate.deny(q.request_id, LUIS, at(10), note="One at a time.")
    late = scenario_action("g4-book-after-hours")
    gate.propose(late, at(11))
    gate.propose(scenario_action("g2-send-email"), at(12))
    gate.propose("{not json", at(13))
    gate.propose(note, at(14))                     # repeated
    gate.expire_due(at(200))
    assert replay(gate.conn).ok
    return gate


def tamper(conn, sql: str, params=()) -> None:
    """What someone with write access to the file could do: remove the guard, then edit."""
    conn.execute("DROP TRIGGER IF EXISTS events_no_update")
    conn.execute("DROP TRIGGER IF EXISTS events_no_delete")
    conn.execute(sql, params)


def rechain(conn, from_seq: int) -> None:
    """A careful forger: recompute every hash from `from_seq` on so the chain itself verifies again."""
    rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
    prev = audit.GENESIS
    for r in rows:
        if r["seq"] >= from_seq:
            h = audit.event_hash(r["seq"], r["ts"], r["type"], r["action_id"], r["body"], prev)
            conn.execute("UPDATE events SET prev_hash = ?, hash = ? WHERE seq = ?", (prev, h, r["seq"]))
            prev = h
        else:
            prev = r["hash"]


def seq_of(conn, type_: str, nth: int = 0) -> int:
    return conn.execute("SELECT seq FROM events WHERE type = ? ORDER BY seq", (type_,)).fetchall()[nth]["seq"]


# -- INV-11 -------------------------------------------------------------------------------


@pytest.mark.inv("INV-11")
def test_the_log_covers_every_step_of_an_action(busy):
    seen = set(event_types(busy.conn))
    assert {"policy.loaded", "action.proposed", "decision.recorded", "hold.created", "approval.granted",
            "approval.denied", "approval.refused", "hold.expired", "execution.started", "execution.succeeded",
            "execution.refused", "execution.blocked", "proposal.repeated"} <= seen
    assert seen <= set(audit.EVENT_TYPES)


@pytest.mark.inv("INV-11")
def test_events_cannot_be_updated_or_deleted_through_the_database(busy):
    for sql in ("UPDATE events SET body = '{}' WHERE seq = 3", "DELETE FROM events WHERE seq = 3", "DELETE FROM events"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            busy.conn.execute(sql)
    assert replay(busy.conn).ok


@pytest.mark.inv("INV-11")
def test_the_chain_links_every_event_to_the_one_before(busy):
    rows = audit.read_events(busy.conn)
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    assert rows[0]["prev_hash"] == audit.GENESIS
    for before, after in zip(rows, rows[1:]):
        assert after["prev_hash"] == before["hash"]
        assert after["hash"] == audit.event_hash(after["seq"], after["ts"], after["type"], after["action_id"],
                                                 after["body"], before["hash"])
    assert audit.verify_chain(rows) == []
    assert audit.head(busy.conn) == (rows[-1]["seq"], rows[-1]["hash"])


@pytest.mark.inv("INV-11")
def test_a_state_change_and_its_event_are_one_transaction(gate, fake):
    """If the event cannot be written, the state change does not happen either."""
    action = scenario_action("refund-large")
    p = gate.propose(action, at(1))
    before = (len(audit.read_events(gate.conn)), gate.action(p.action_id)["state"])
    real_append = audit.append

    def failing_append(conn, **kw):
        real_append(conn, **kw)
        raise SimulatedCrash("died while writing the event")

    audit.append = failing_append
    try:
        for call in (lambda: gate.approve(p.request_id, DANA, at(2)),
                     lambda: gate.deny(p.request_id, DANA, at(2)),
                     lambda: gate.expire_due(at(500)),
                     lambda: gate.propose(scenario_action("g4-book"), at(2))):
            with pytest.raises(SimulatedCrash):
                call()
    finally:
        audit.append = real_append
    assert (len(audit.read_events(gate.conn)), gate.action(p.action_id)["state"]) == before
    assert gate.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1
    assert gate.conn.execute("SELECT status FROM approvals").fetchone()["status"] == "pending"
    assert replay(gate.conn).ok


@pytest.mark.inv("INV-11")
def test_every_action_state_is_explained_by_the_log(busy):
    report = replay(busy.conn)
    table = {r["action_id"]: r["state"] for r in busy.conn.execute("SELECT action_id, state FROM actions")}
    assert report.actions == table
    assert sorted(table.values()) == ["denied", "expired", "rejected", "succeeded", "succeeded"]


# -- INV-12 -------------------------------------------------------------------------------


@pytest.mark.inv("INV-12")
def test_replay_rebuilds_every_decision_from_the_log_alone(busy):
    """Wipe the working tables: the log by itself still yields every decision and state."""
    before = replay(busy.conn)
    decisions = busy.conn.execute("SELECT COUNT(*) FROM events WHERE type = 'decision.recorded'").fetchone()[0]
    assert before.decisions_checked == decisions and before.decisions_not_rederivable == 0
    for table in ("executions", "approvals", "actions", "policies"):
        busy.conn.execute(f"DELETE FROM {table}")
    after = replay(busy.conn)
    assert (after.decisions_checked, after.actions) == (before.decisions_checked, before.actions)
    assert {p.kind for p in after.problems} == {"state_disagrees_with_log"}  # it also says the tables are gone
    assert not [p for p in after.problems if p.seq is not None]


@pytest.mark.inv("INV-12")
def test_changing_any_single_row_is_detected_and_that_row_is_named(busy):
    total = len(audit.read_events(busy.conn))
    for seq in range(1, total + 1):
        original = busy.conn.execute("SELECT body FROM events WHERE seq = ?", (seq,)).fetchone()["body"]
        tamper(busy.conn, "UPDATE events SET body = ? WHERE seq = ?", (original.replace("}", ',"x":1}', 1), seq))
        report = replay(busy.conn)
        assert not report.ok
        assert Problem_at(report, seq, "hash_mismatch"), f"row {seq} changed but not named"
        busy.conn.execute("UPDATE events SET body = ? WHERE seq = ?", (original, seq))
    assert replay(busy.conn).ok


def Problem_at(report, seq, kind) -> bool:
    return any(p.seq == seq and p.kind == kind for p in report.problems)


@pytest.mark.inv("INV-12")
@pytest.mark.parametrize("column, value", [("ts", "2020-01-01T00:00:00.000000Z"), ("type", "approval.granted"),
                                           ("action_id", "act-0000000000000000"), ("prev_hash", "f" * 64),
                                           ("hash", "f" * 64)])
def test_changing_any_column_of_a_row_is_detected(busy, column, value):
    seq = seq_of(busy.conn, "approval.denied")
    tamper(busy.conn, f"UPDATE events SET {column} = ? WHERE seq = ?", (value, seq))
    report = replay(busy.conn)
    assert any(p.seq in (seq, seq + 1) and p.kind in ("hash_mismatch", "broken_link") for p in report.problems)


@pytest.mark.inv("INV-12")
def test_a_deny_rewritten_as_allow_is_caught_even_when_the_forger_repairs_the_chain(busy):
    seq = next(r["seq"] for r in audit.read_events(busy.conn)
               if r["type"] == "decision.recorded" and json.loads(r["body"])["rule_id"] == "R-G2-NO-SEND")
    body = json.loads(busy.conn.execute("SELECT body FROM events WHERE seq = ?", (seq,)).fetchone()["body"])
    body.update(outcome="allow", rule_id="R-G2-NOTE-SYNTHETIC", reason="Looks fine.")
    tamper(busy.conn, "UPDATE events SET body = ? WHERE seq = ?", (canonical(body), seq))
    report = replay(busy.conn)
    assert Problem_at(report, seq, "hash_mismatch")

    rechain(busy.conn, seq)  # now every hash and link is consistent again
    assert audit.verify_chain(audit.read_events(busy.conn)) == []
    report = replay(busy.conn)
    assert Problem_at(report, seq, "decision_mismatch"), [str(p) for p in report.problems]
    assert "deny by R-G2-NO-SEND" in next(p.detail for p in report.problems if p.kind == "decision_mismatch")


@pytest.mark.inv("INV-12")
def test_a_forged_approval_by_the_agent_itself_is_caught_even_with_a_repaired_chain(busy):
    seq = seq_of(busy.conn, "approval.granted")
    body = json.loads(busy.conn.execute("SELECT body FROM events WHERE seq = ?", (seq,)).fetchone()["body"])
    body["by"] = "g4-intake-desk"
    tamper(busy.conn, "UPDATE events SET body = ? WHERE seq = ?", (canonical(body), seq))
    rechain(busy.conn, seq)
    assert Problem_at(replay(busy.conn), seq, "illegal_step")


@pytest.mark.inv("INV-12")
def test_a_removed_approval_leaves_an_execution_the_log_cannot_justify(busy):
    seq = seq_of(busy.conn, "approval.granted")
    tamper(busy.conn, "DELETE FROM events WHERE seq = ?", (seq,))
    report = replay(busy.conn)
    assert Problem_at(report, seq + 1, "sequence_gap") and Problem_at(report, seq + 1, "broken_link")
    started = seq_of(busy.conn, "execution.started", 1)
    assert Problem_at(report, started, "illegal_step")


@pytest.mark.inv("INV-12")
def test_an_inserted_event_is_detected(busy):
    last = audit.read_events(busy.conn)[-1]
    busy.conn.execute("INSERT INTO events (seq, ts, type, action_id, body, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                      (last["seq"] + 1, last["ts"], "approval.granted", None, "{}", last["hash"], "0" * 64))
    assert Problem_at(replay(busy.conn), last["seq"] + 1, "hash_mismatch")


@pytest.mark.inv("INV-12")
def test_a_cut_off_tail_is_detected_by_the_tables_and_by_an_expected_head(busy):
    head_seq, head_hash = audit.head(busy.conn)
    assert replay(busy.conn, expect_head=head_hash).ok
    tamper(busy.conn, "DELETE FROM events WHERE seq > ?", (head_seq - 1,))  # drop the last event (an expiry)
    assert audit.verify_chain(audit.read_events(busy.conn)) == []  # the chain alone cannot see a missing tail
    report = replay(busy.conn)
    assert [p.kind for p in report.problems].count("state_disagrees_with_log") >= 1
    report = replay(busy.conn, expect_head=head_hash)
    assert any(p.kind == "head_mismatch" for p in report.problems)


@pytest.mark.inv("INV-12")
def test_a_state_table_edited_behind_the_log_is_detected(busy):
    denied = busy.conn.execute("SELECT action_id FROM actions WHERE state = 'denied'").fetchone()["action_id"]
    busy.conn.execute("UPDATE actions SET state = 'allowed', outcome = 'allow' WHERE action_id = ?", (denied,))
    report = replay(busy.conn)
    assert not report.ok and all(p.kind == "state_disagrees_with_log" for p in report.problems)
    assert any(denied in p.detail for p in report.problems)


@pytest.mark.inv("INV-12")
def test_an_unreadable_proposal_is_counted_not_silently_passed(conn):
    gate = Gatehouse(conn)
    gate.load_policy(fixtures.demo_policy(), at(0))
    gate.propose("x" * 70000, at(1))
    gate.propose(b"\xff\xfe", at(2))
    report = replay(conn)
    assert report.ok and (report.decisions_checked, report.decisions_not_rederivable) == (0, 2)
