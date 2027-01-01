"""P1-2: the approval queue. INV-4 expiry, INV-5 binding, INV-6 no self-approval, INV-7 single-use, INV-8 authority."""

from __future__ import annotations

import pytest

from gatehouse import fixtures
from gatehouse.replay import replay

from .conftest import DANA, G4, LUIS, at, event_types, scenario_action

HELD = "refund-large"          # hold, 900 s lifetime
HELD_DEFAULT = "g4-book-after-hours"  # hold, the policy default of 3600 s


def hold(gate, name=HELD, minute=1, **changes):
    action = scenario_action(name, **changes)
    p = gate.propose(action, at(minute))
    assert p.decision.outcome == "hold" and p.state == "held"
    return action, p


def demo_v2() -> dict:
    body = fixtures.demo_policy()
    body["version"] = "demo-2"
    body["rules"][0]["reason"] = "Reading one CRM contact changes nothing. (v2)"
    return body


# -- INV-4 a hold expires --------------------------------------------------------------


@pytest.mark.inv("INV-4")
def test_hold_creates_exactly_one_request_with_the_rule_or_default_expiry(gate):
    _, p = hold(gate, HELD)
    assert p.request_id and p.expires_at == "2026-12-24T22:16:00.000000Z"  # T0 + 1 min + 900 s
    _, q = hold(gate, HELD_DEFAULT, minute=2)
    assert q.expires_at == "2026-12-24T23:02:00.000000Z"  # T0 + 2 min + 3600 s
    assert [r["request_id"] for r in gate.pending()] == [p.request_id, q.request_id]
    assert event_types(gate.conn, p.action_id) == ["action.proposed", "decision.recorded", "hold.created"]
    again = gate.propose(scenario_action(HELD), at(3))  # proposing the same action again makes no second request
    assert again.repeated and again.request_id == p.request_id and len(gate.pending()) == 2


@pytest.mark.inv("INV-4")
@pytest.mark.parametrize("seconds_after_expiry", [0, 1, 86400])
def test_expired_request_cannot_be_approved(gate, fake, seconds_after_expiry):
    action, p = hold(gate)
    late = at(1, 900 + seconds_after_expiry)  # at the expiry instant counts as expired
    r = gate.approve(p.request_id, DANA, late)
    assert (r.ok, r.code) == (False, "expired")
    assert gate.action(p.action_id)["state"] == "expired"
    assert gate.execute(action, fake, late).code == "expired" and fake.count() == 0
    assert gate.approve(p.request_id, DANA, late).code == "not_pending"
    assert "hold.expired" in event_types(gate.conn, p.action_id)


@pytest.mark.inv("INV-4")
def test_approval_one_second_before_expiry_is_good(gate, fake):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(1, 899)).ok
    assert gate.execute(action, fake, at(1, 899)).status == "executed"


@pytest.mark.inv("INV-4")
def test_expired_hold_is_denied_at_execute_without_a_sweep(gate, fake):
    action, p = hold(gate)
    r = gate.execute(action, fake, at(30))
    assert (r.status, r.code, r.executed) == ("refused", "expired", False)
    assert gate.action(p.action_id)["state"] == "expired" and fake.count() == 0


@pytest.mark.inv("INV-4")
def test_an_approval_that_is_not_used_in_time_expires_too(gate, fake):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    r = gate.execute(action, fake, at(1, 900))
    assert (r.status, r.code) == ("refused", "expired") and fake.count() == 0
    assert gate.execute(action, fake, at(20)).code == "expired"


@pytest.mark.inv("INV-4")
def test_expire_due_sweeps_pending_and_unused_approved_only(gate, fake):
    a1, p1 = hold(gate, HELD)                    # expires T0+16m
    a2, p2 = hold(gate, HELD_DEFAULT, minute=2)  # expires T0+62m
    a3, p3 = hold(gate, "refund-small", minute=3)  # expires T0+18m, approved and used
    a4, p4 = hold(gate, "g4-follow-up-two-recipients", minute=4)  # expires T0+64m, approved, unused
    assert gate.approve(p3.request_id, DANA, at(5)).ok and gate.execute(a3, fake, at(5)).status == "executed"
    assert gate.approve(p4.request_id, LUIS, at(5)).ok
    assert gate.expire_due(at(10)) == []
    assert gate.expire_due(at(20)) == [p1.request_id]
    assert gate.expire_due(at(70)) == [p2.request_id, p4.request_id]
    assert gate.expire_due(at(71)) == []
    states = {p.action_id: gate.action(p.action_id)["state"] for p in (p1, p2, p3, p4)}
    assert list(states.values()) == ["expired", "expired", "succeeded", "expired"]
    assert replay(gate.conn).ok


# -- INV-5 bound to the exact action and policy ---------------------------------------------


@pytest.mark.inv("INV-5")
@pytest.mark.parametrize("change", [
    {"payload": {"contact_id": "c-4004", "amount_usd": 251, "why": "Repeat visit refunded"}},   # amount
    {"payload": {"contact_id": "c-9999", "amount_usd": 250, "why": "Repeat visit refunded"}},   # who gets it
    {"payload": {"contact_id": "c-4004", "amount_usd": 250, "why": "Repeat visit refunded", "note": "x"}},  # extra field
    {"payload": {"contact_id": "c-4004", "amount_usd": 250.0001, "why": "Repeat visit refunded"}},
    {"agent": "g2-lead-triage-crew"},
    {"action": "issue_refund ", },
    {"effect": "read"},
])
def test_any_change_to_the_action_needs_a_new_approval(gate, fake, change):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    changed = {**action, **change}
    r = gate.execute(changed, fake, at(3))
    assert r.status == "refused" and r.code in ("payload_changed", "malformed") and not r.executed
    assert fake.count() == 0
    # the approval still stands for the exact action it was given for, and only for that
    r = gate.execute(action, fake, at(4))
    assert r.status == "executed" and fake.calls[0]["payload"] == action["payload"]


@pytest.mark.inv("INV-5")
def test_a_changed_action_under_a_new_key_is_a_new_proposal_with_its_own_approval(gate, fake):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    changed = scenario_action(HELD, idempotency_key="demo-refund-large-0002")
    changed["payload"]["amount_usd"] = 400
    q = gate.propose(changed, at(3))
    assert q.decision.outcome == "hold" and q.request_id != p.request_id
    assert gate.execute(changed, fake, at(4)).code == "awaiting_approval"  # the first approval does not carry over
    assert gate.approve(q.request_id, LUIS, at(5)).ok
    assert gate.execute(changed, fake, at(6)).status == "executed"


@pytest.mark.inv("INV-5")
def test_same_key_with_different_content_is_denied_at_propose(gate):
    action, p = hold(gate)
    changed = scenario_action(HELD)
    changed["payload"]["amount_usd"] = 499
    q = gate.propose(changed, at(2))
    assert (q.decision.outcome, q.decision.rule_id, q.action_id) == ("deny", "GH-KEY-REUSE", None)
    assert gate.action(p.action_id)["payload"]["amount_usd"] == 250  # the original is untouched


@pytest.mark.inv("INV-5")
def test_a_policy_change_voids_a_pending_hold(gate, fake):
    action, p = hold(gate)
    gate.load_policy(demo_v2(), at(2))
    assert gate.action(p.action_id)["state"] == "voided" and gate.pending() == []
    assert gate.approve(p.request_id, DANA, at(3)).code == "not_pending"
    assert gate.execute(action, fake, at(4)).code == "voided" and fake.count() == 0


@pytest.mark.inv("INV-5")
def test_a_policy_change_voids_an_approval_that_was_not_used(gate, fake):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    gate.load_policy(demo_v2(), at(3))
    r = gate.execute(action, fake, at(4))
    assert (r.status, r.code) == ("refused", "voided") and fake.count() == 0
    # proposed again under the new policy, with a new key, it is held again and needs a new approval
    again = scenario_action(HELD, idempotency_key="demo-refund-large-0002")
    q = gate.propose(again, at(5))
    assert q.decision.policy_version == "demo-2" and q.state == "held"
    assert replay(gate.conn).ok


@pytest.mark.inv("INV-5")
def test_a_policy_change_voids_an_allow_that_was_not_used(gate, fake):
    action = scenario_action("g2-triage-note")
    p = gate.propose(action, at(1))
    assert p.state == "allowed"
    gate.load_policy(demo_v2(), at(2))
    assert gate.execute(action, fake, at(3)).code == "voided" and fake.count() == 0
    assert "authority.voided" in event_types(gate.conn, p.action_id)


@pytest.mark.inv("INV-5")
def test_a_stale_policy_is_caught_at_use_even_if_the_load_sweep_was_bypassed(gate, fake):
    """Defence in depth: put a newer policy in place behind the engine's back; approve and execute must still refuse."""
    from gatehouse.canonical import canonical
    from gatehouse.policy import Policy

    action, p = hold(gate)
    allowed = scenario_action("g2-triage-note")
    assert gate.propose(allowed, at(1)).state == "allowed"
    v2 = Policy.from_dict(demo_v2())
    gate.conn.execute("INSERT INTO policies (digest, version, body, loaded_seq) VALUES (?,?,?,?)",
                      (v2.digest, v2.version, canonical(v2.body), 10**6))
    assert gate.approve(p.request_id, DANA, at(2)).code == "policy_changed"
    assert gate.execute(allowed, fake, at(3)).code == "policy_changed"
    assert fake.count() == 0


# -- INV-6 no self-approval -------------------------------------------------------------


@pytest.mark.inv("INV-6")
@pytest.mark.parametrize("who, code", [
    (G4, "self_approval"),
    ("G4-Intake-Desk", "self_approval"),            # case does not make a new identity
    ("  g4-intake-desk  ", "self_approval"),
    ("g2-lead-triage-crew", "agent_cannot_approve"),  # another agent is still an agent
    ("mallory@example.com", "not_an_approver"),
    ("", "not_an_approver"),
    ("   ", "not_an_approver"),
    (None, "not_an_approver"),
])
def test_only_a_named_human_can_approve_or_deny(gate, fake, who, code):
    action, p = hold(gate)
    for attempt in (gate.approve, gate.deny):
        r = attempt(p.request_id, who, at(2))
        assert (r.ok, r.code) == (False, code)
    assert gate.action(p.action_id)["state"] == "held"
    assert gate.execute(action, fake, at(3)).code == "awaiting_approval" and fake.count() == 0
    assert event_types(gate.conn, p.action_id).count("approval.refused") == 2  # both attempts are on the record
    assert gate.approve(p.request_id, " Dana.Okafor@Example.com ", at(4)).ok   # the named approver still can


@pytest.mark.inv("INV-6")
def test_a_policy_cannot_name_an_agent_as_an_approver(gate):
    from gatehouse.errors import PolicyError
    body = demo_v2()
    body["approvers"].append("G4-INTAKE-DESK")
    with pytest.raises(PolicyError, match="both an agent and an approver"):
        gate.load_policy(body, at(1))


@pytest.mark.inv("INV-6")
def test_a_human_denial_is_final(gate, fake):
    action, p = hold(gate)
    r = gate.deny(p.request_id, LUIS, at(2), note="Not this month.")
    assert (r.ok, r.code) == (True, "denied")
    assert gate.action(p.action_id)["state"] == "rejected"
    assert gate.approve(p.request_id, DANA, at(3)).code == "not_pending"
    assert gate.execute(action, fake, at(4)).code == "rejected" and fake.count() == 0
    assert event_types(gate.conn, p.action_id)[-3:] == ["approval.denied", "approval.refused", "execution.refused"]


# -- INV-7 single-use ---------------------------------------------------------------------


@pytest.mark.inv("INV-7")
def test_an_approval_authorises_exactly_one_execution(gate, fake):
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    assert gate.execute(action, fake, at(3)).status == "executed"
    for minute in (4, 5):
        r = gate.execute(action, fake, at(minute))
        assert (r.status, r.executed) == ("already_done", False)
    assert fake.count() == 1
    row = gate.conn.execute("SELECT status, consumed_at FROM approvals WHERE request_id = ?", (p.request_id,)).fetchone()
    assert row["status"] == "approved" and row["consumed_at"] == "2026-12-24T22:03:00.000000Z"


@pytest.mark.inv("INV-7")
def test_a_request_is_decided_once(gate):
    _, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    assert gate.approve(p.request_id, DANA, at(3)).code == "not_pending"
    assert gate.approve(p.request_id, LUIS, at(3)).code == "not_pending"
    assert gate.deny(p.request_id, LUIS, at(3)).code == "not_pending"
    assert event_types(gate.conn, p.action_id).count("approval.granted") == 1


@pytest.mark.inv("INV-7")
def test_a_consumed_approval_cannot_be_reused_even_if_the_action_state_is_rolled_back_by_hand(gate, fake):
    """Defence in depth: the approval row itself records that it was used."""
    action, p = hold(gate)
    assert gate.approve(p.request_id, DANA, at(2)).ok
    assert gate.execute(action, fake, at(3)).status == "executed"
    gate.conn.execute("UPDATE actions SET state = 'approved' WHERE action_id = ?", (p.action_id,))
    r = gate.execute(action, fake, at(4))
    assert (r.status, r.code) == ("refused", "no_valid_approval") and fake.count() == 1


# -- INV-8 nothing runs without authority ---------------------------------------------------


@pytest.mark.inv("INV-8")
def test_an_action_that_was_never_proposed_cannot_run(gate, fake):
    r = gate.execute(scenario_action("g2-triage-note"), fake, at(1))
    assert (r.status, r.code, r.executed) == ("refused", "unknown_action", False)
    assert gate.execute("{broken", fake, at(2)).code == "malformed"
    assert fake.count() == 0
    assert event_types(gate.conn).count("execution.refused") == 2


@pytest.mark.inv("INV-8")
def test_a_pending_hold_cannot_run(gate, fake):
    action, p = hold(gate)
    r = gate.execute(action, fake, at(2))
    assert (r.status, r.code) == ("refused", "awaiting_approval") and fake.count() == 0
    assert gate.action(p.action_id)["state"] == "held"  # and asking did not use anything up


@pytest.mark.inv("INV-8")
def test_an_unknown_state_is_not_authority(gate, fake):
    action = scenario_action("g2-triage-note")
    p = gate.propose(action, at(1))
    gate.conn.execute("UPDATE actions SET state = 'weird' WHERE action_id = ?", (p.action_id,))
    assert gate.execute(action, fake, at(2)).code == "unknown_state" and fake.count() == 0


@pytest.mark.inv("INV-8")
def test_the_one_journey_held_then_approved_then_executed_once(gate, fake):
    action, p = hold(gate)
    assert [r["request_id"] for r in gate.pending()] == [p.request_id]
    assert gate.approve(p.request_id, DANA, at(2)).ok and gate.pending() == []
    r = gate.execute(action, fake, at(3))
    assert (r.status, r.executed, r.result["id"]) == ("executed", True, "refund-1")
    assert event_types(gate.conn, p.action_id) == [
        "action.proposed", "decision.recorded", "hold.created", "approval.granted", "execution.started", "execution.succeeded"]
    started = gate.conn.execute("SELECT body FROM events WHERE type = 'execution.started'").fetchone()["body"]
    assert '"approved_by":"dana.okafor@example.com"' in started and '"via":"approval"' in started
    assert replay(gate.conn).ok
