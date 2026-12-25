"""P1-1: the policy model. INV-1 fail closed, INV-2 explained and deterministic, INV-3 most restrictive wins."""

from __future__ import annotations

import copy
import json

import pytest

from gatehouse import fixtures
from gatehouse import model as m
from gatehouse.engine import Gatehouse
from gatehouse.errors import PolicyError
from gatehouse.policy import Policy, evaluate_raw

from .conftest import G2, G4, at, scenario_action


def policy_with(rules: list[dict], **over) -> Policy:
    body = {"version": "t-1", "default_hold_ttl_seconds": 600, "agents": [G2, G4], "approvers": ["dana"],
            "tools": {"hubspot": {"create_note": "reversible_write", "get_contact": "read"},
                      "billing": {"issue_refund": "irreversible"},
                      "outbox": {"send_follow_up": "reaches_people"}},
            "rules": rules}
    body.update(over)
    return Policy.from_dict(body)


def act(tool="hubspot", action="create_note", effect="reversible_write", payload=None, agent=G2, key="k-1") -> dict:
    return {"agent": agent, "tool": tool, "action": action, "effect": effect,
            "payload": {"contact_email": "a@example.com"} if payload is None else payload, "idempotency_key": key}


ALLOW_ALL = {"id": "R-ALLOW-ALL", "agent": "*", "tool": "*", "action": "*", "decision": "allow", "reason": "Everything."}


# -- INV-1 fail closed ------------------------------------------------------------------


@pytest.mark.inv("INV-1")
def test_no_policy_loaded_is_deny(conn):
    p = Gatehouse(conn).propose(scenario_action("g2-read-contact"), at(1))
    assert (p.decision.outcome, p.decision.rule_id) == ("deny", m.GH_NO_POLICY)
    assert p.action_id is None


@pytest.mark.inv("INV-1")
@pytest.mark.parametrize("change, rule_id", [
    ({"agent": "someone-else"}, m.GH_UNKNOWN_AGENT),
    ({"tool": "slack"}, m.GH_UNKNOWN_TOOL),
    ({"action": "delete_contact"}, m.GH_UNKNOWN_ACTION),
    ({"effect": "read"}, m.GH_EFFECT_MISMATCH),        # understated
    ({"effect": "irreversible"}, m.GH_EFFECT_MISMATCH),  # overstated is still a disagreement
])
def test_unknown_or_mismatched_is_deny_even_under_an_allow_everything_rule(change, rule_id):
    policy = policy_with([ALLOW_ALL])
    assert policy.evaluate(m.parse_action(act())).outcome == "allow"  # the rule really would allow it
    _, d = evaluate_raw(policy, {**act(), **change})
    assert (d.outcome, d.rule_id) == ("deny", rule_id)


@pytest.mark.inv("INV-1")
@pytest.mark.parametrize("raw, rule_id", [
    ("{not json", m.GH_UNPARSEABLE),
    ("", m.GH_UNPARSEABLE),
    (b"\xff\xfe\x00", m.GH_UNPARSEABLE),
    ('{"agent": NaN}', m.GH_UNPARSEABLE),
    ("[1, 2, 3]", m.GH_MALFORMED),
    ("null", m.GH_MALFORMED),
    (42, m.GH_MALFORMED),
    (None, m.GH_MALFORMED),
    ({k: v for k, v in act().items() if k != "idempotency_key"}, m.GH_MALFORMED),
    ({k: v for k, v in act().items() if k != "effect"}, m.GH_MALFORMED),
    ({**act(), "payload": "a string"}, m.GH_MALFORMED),
    ({**act(), "payload": [1]}, m.GH_MALFORMED),
    ({**act(), "payload": {"x": float("nan")}}, m.GH_MALFORMED),
    ({**act(), "effect": "harmless"}, m.GH_MALFORMED),
    ({**act(), "agent": ""}, m.GH_MALFORMED),
    ({**act(), "agent": " g2-lead-triage-crew"}, m.GH_MALFORMED),
    ({**act(), "tool": 7}, m.GH_MALFORMED),
    ({**act(), "approved": True}, m.GH_MALFORMED),
    ("x" * (m.MAX_RAW_CHARS + 1), m.GH_OVERSIZE),
    ({**act(), "payload": {"body": "x" * (m.MAX_RAW_CHARS + 1)}}, m.GH_OVERSIZE),
])
def test_unreadable_proposal_is_deny_and_never_raises(conn, raw, rule_id):
    gate = Gatehouse(conn)
    gate.load_policy(policy_with([ALLOW_ALL]).body, at(0))
    p = gate.propose(raw, at(1))
    assert (p.decision.outcome, p.decision.rule_id, p.state, p.action_id) == ("deny", rule_id, "denied", None)


@pytest.mark.inv("INV-1")
def test_no_matching_rule_is_deny():
    policy = policy_with([{"id": "R-G4-ONLY", "agent": G4, "tool": "hubspot", "action": "create_note",
                           "decision": "allow", "reason": "Desk only."}])
    d = policy.evaluate(m.parse_action(act(agent=G2)))
    assert (d.outcome, d.rule_id) == ("deny", m.GH_NO_RULE)
    assert policy_with([]).evaluate(m.parse_action(act())).rule_id == m.GH_NO_RULE


@pytest.mark.inv("INV-1")
@pytest.mark.parametrize("payload", [{}, {"amount_usd": "40"}, {"amount_usd": True}, {"amount_usd": None},
                                      {"amount_usd": [40]}, {"amount": {"usd": 40}}])
def test_condition_that_cannot_be_evaluated_is_deny_not_a_skipped_rule(payload):
    # Without the fail-closed rule, the broad allow below would be the only match and the refund would go through.
    policy = policy_with([
        {"id": "R-BIG", "agent": "*", "tool": "billing", "action": "issue_refund",
         "when": [{"field": "amount_usd", "op": "gt", "value": 100}], "decision": "deny", "reason": "Too big."},
        {"id": "R-ANY", "agent": "*", "tool": "billing", "action": "issue_refund", "decision": "allow", "reason": "Refunds ok."},
    ])
    d = policy.evaluate(m.parse_action(act("billing", "issue_refund", "irreversible", payload)))
    assert (d.outcome, d.rule_id) == ("deny", m.GH_CONDITION_ERROR)
    assert "R-BIG" in d.reason


@pytest.mark.inv("INV-1")
def test_denied_proposal_cannot_be_executed(gate, fake):
    action = scenario_action("g2-send-email")
    assert gate.propose(action, at(1)).decision.outcome == "deny"
    r = gate.execute(action, fake, at(2))
    assert (r.status, r.code, r.executed) == ("refused", "denied", False)
    assert fake.count() == 0


# -- INV-2 explained and deterministic ----------------------------------------------------


@pytest.mark.inv("INV-2")
def test_every_packaged_scenario_gets_an_explained_decision(gate):
    policy = gate.active_policy()
    for s in fixtures.scenarios():
        p = gate.propose(copy.deepcopy(s["action"]), at(1))
        d = p.decision
        assert d.outcome in m.OUTCOMES
        assert d.rule_id and d.reason.strip() and d.reason.strip()[-1] == "."
        assert (d.policy_version, d.policy_digest) == (policy.version, policy.digest)


@pytest.mark.inv("INV-2")
def test_same_action_same_policy_same_decision_whatever_the_key_order():
    policy = Policy.from_dict(fixtures.demo_policy())
    for s in fixtures.scenarios():
        a = s["action"]
        shuffled = json.loads(json.dumps({k: a[k] for k in reversed(list(a))}))
        first = evaluate_raw(policy, copy.deepcopy(a))[1]
        assert first == evaluate_raw(policy, shuffled)[1] == evaluate_raw(policy, json.dumps(a))[1]


@pytest.mark.inv("INV-2")
def test_policy_digest_changes_with_any_content_change_and_not_with_key_order():
    body = fixtures.demo_policy()
    same = json.loads(json.dumps(body, sort_keys=True))
    assert Policy.from_dict(body).digest == Policy.from_dict(same).digest
    changed = copy.deepcopy(body)
    changed["rules"][0]["reason"] += " Edited."
    assert Policy.from_dict(changed).digest != Policy.from_dict(body).digest


@pytest.mark.inv("INV-2")
@pytest.mark.parametrize("break_it", [
    lambda b: b.pop("approvers"),
    lambda b: b.update(extra_field=1),
    lambda b: b.update(default_hold_ttl_seconds=0),
    lambda b: b.update(approvers=b["approvers"] + ["G2-Lead-Triage-Crew"]),  # an agent as approver, different case
    lambda b: b["rules"].append(dict(b["rules"][0])),  # duplicate id
    lambda b: b["rules"][0].update(id="GH-MINE"),
    lambda b: b["rules"][0].update(decision="maybe"),
    lambda b: b["rules"][0].update(tool="nope"),
    lambda b: b["rules"][0].update(agent="nobody"),
    lambda b: b["rules"][0].update(when=[{"field": "x", "op": "matches", "value": ".*"}]),
    lambda b: b["rules"][0].update(when=[{"field": "x", "op": "gt", "value": "ten"}]),
    lambda b: b["rules"][0].update(reason=""),
    lambda b: b["tools"]["hubspot"].update(create_note="harmless"),
])
def test_invalid_policy_is_refused_whole(gate, break_it):
    body = fixtures.demo_policy()
    body["version"] = "demo-2"
    break_it(body)
    with pytest.raises(PolicyError):
        gate.load_policy(body, at(1))
    assert gate.active_policy().version == "demo-1"  # the old policy stays in force


@pytest.mark.inv("INV-2")
def test_a_changed_policy_needs_a_new_version(gate):
    body = fixtures.demo_policy()
    body["rules"][0]["reason"] = "Changed without a version bump."
    with pytest.raises(PolicyError, match="new version"):
        gate.load_policy(body, at(1))
    assert gate.load_policy(fixtures.demo_policy(), at(2)).version == "demo-1"  # reloading identical content is a no-op
    assert gate.conn.execute("SELECT COUNT(*) FROM events WHERE type = 'policy.loaded'").fetchone()[0] == 1


# -- INV-3 most restrictive wins; irreversible is never auto-allowed -----------------------


@pytest.mark.inv("INV-3")
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0)])
def test_most_restrictive_matching_rule_wins_whatever_the_order(order):
    rules = [
        {"id": "R-A", "agent": "*", "tool": "hubspot", "action": "create_note", "decision": "allow", "reason": "Allow."},
        {"id": "R-H", "agent": "*", "tool": "hubspot", "action": "*", "decision": "hold", "reason": "Hold."},
        {"id": "R-D", "agent": G2, "tool": "*", "action": "*", "decision": "deny", "reason": "Deny."},
    ]
    d = policy_with([rules[i] for i in order]).evaluate(m.parse_action(act()))
    assert (d.outcome, d.rule_id) == ("deny", "R-D")
    d = policy_with([rules[i] for i in order if rules[i]["id"] != "R-D"]).evaluate(m.parse_action(act()))
    assert (d.outcome, d.rule_id) == ("hold", "R-H")


@pytest.mark.inv("INV-3")
def test_irreversible_action_is_never_auto_allowed():
    policy = policy_with([ALLOW_ALL])
    d = policy.evaluate(m.parse_action(act("billing", "issue_refund", "irreversible", {"amount_usd": 1})))
    assert (d.outcome, d.rule_id, d.hold_ttl_seconds) == ("hold", "R-ALLOW-ALL", 600)
    assert "irreversible" in d.reason
    # the other tiers are not raised
    assert policy.evaluate(m.parse_action(act("outbox", "send_follow_up", "reaches_people", {}))).outcome == "allow"


@pytest.mark.inv("INV-3")
@pytest.mark.parametrize("amount, outcome, rule_id", [
    (0, "hold", "R-REFUND-SMALL"), (100, "hold", "R-REFUND-SMALL"), (100.01, "hold", "R-REFUND-LARGE"),
    (500, "hold", "R-REFUND-LARGE"), (500.01, "deny", "R-REFUND-TOO-LARGE"), (10**9, "deny", "R-REFUND-TOO-LARGE"),
])
def test_amount_thresholds_in_the_demo_policy(amount, outcome, rule_id):
    policy = Policy.from_dict(fixtures.demo_policy())
    payload = {"contact_id": "c-4004", "amount_usd": amount, "why": "test"}
    d = policy.evaluate(m.parse_action(act("billing", "issue_refund", "irreversible", payload, agent=G4)))
    assert (d.outcome, d.rule_id) == (outcome, rule_id)


@pytest.mark.inv("INV-3")
@pytest.mark.parametrize("recipients, consent, outcome", [
    (["c-1"], True, "allow"), (["c-1", "c-2"], True, "hold"), (["c-1"], False, "deny"),
    (["c-1", "c-2"], False, "deny"),  # deny beats hold
    ([], True, "deny"),               # nobody to send to: no rule matches
])
def test_recipient_count_and_consent_in_the_demo_policy(recipients, consent, outcome):
    policy = Policy.from_dict(fixtures.demo_policy())
    payload = {"intake_id": "in-1", "recipients": recipients, "channel": "sms", "consent": consent, "body": "Hello"}
    d = policy.evaluate(m.parse_action(act("outbox", "send_follow_up", "reaches_people", payload, agent=G4)))
    assert d.outcome == outcome
