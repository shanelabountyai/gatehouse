"""Replay: rebuild every decision and every action's state from the audit log alone, and say what does not add up.

Three independent checks:
  1. the hash chain (`audit.verify_chain`): a changed, removed or inserted row is named;
  2. the decisions: each proposal in the log is evaluated again with the policy the log itself carries, and must
     give the decision the log recorded; each later event must be a legal next step for that action;
  3. the working tables must agree with what the log says happened.

A proposal the log could only keep as a hash (too large, or not text) cannot be evaluated again; replay checks that
it was denied and counts it under `decisions_not_rederivable`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from gatehouse import audit
from gatehouse import model as m
from gatehouse.audit import Problem
from gatehouse.canonical import iso, parse_iso, sha256_hex
from gatehouse.errors import MalformedAction, PolicyError
from gatehouse.policy import Policy, evaluate_raw, key_reuse_decision, norm_id

APPROVAL_STATUS = {"held": "pending", "approved": "approved", "rejected": "denied", "expired": "expired", "voided": "voided"}
EXECUTION_STATE = {"executing": "started", "succeeded": "succeeded", "failed": "failed", "abandoned": "abandoned"}
UNREADABLE_RULES = (m.GH_OVERSIZE, m.GH_MALFORMED, m.GH_UNPARSEABLE)


@dataclass
class ReplayReport:
    events: int = 0
    decisions_checked: int = 0
    decisions_not_rederivable: int = 0
    actions: dict[str, str] = field(default_factory=dict)  # action_id -> state rebuilt from the log
    head_seq: int = 0
    head_hash: str = audit.GENESIS
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "events": self.events, "decisions_checked": self.decisions_checked,
                "decisions_not_rederivable": self.decisions_not_rederivable, "actions": self.actions,
                "head_seq": self.head_seq, "head_hash": self.head_hash,
                "problems": [{"seq": p.seq, "kind": p.kind, "detail": p.detail} for p in self.problems]}


def replay(conn: sqlite3.Connection, expect_head: str | None = None) -> ReplayReport:
    rows = audit.read_events(conn)
    report = ReplayReport(events=len(rows))
    report.problems.extend(audit.verify_chain(rows))
    if rows:
        report.head_seq, report.head_hash = rows[-1]["seq"], rows[-1]["hash"]
    if expect_head is not None and expect_head != report.head_hash:
        report.problems.append(Problem(None, "head_mismatch", f"the log ends at event {report.head_seq} with hash "
                                       f"{report.head_hash}, not the expected {expect_head}: events were removed from "
                                       f"or added to the end"))

    policies: dict[str, Policy] = {}
    active: Policy | None = None
    proposals: dict[int, sqlite3.Row] = {}
    actions: dict[str, dict[str, Any]] = {}
    keys: dict[str, str] = {}

    def bad(seq: int | None, kind: str, detail: str) -> None:
        report.problems.append(Problem(seq, kind, detail))

    for row in rows:
        seq, ts, type_, action_id = row["seq"], row["ts"], row["type"], row["action_id"]
        try:
            body = json.loads(row["body"])
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            continue  # already reported by verify_chain as bad_body

        if type_ == "policy.loaded":
            try:
                policy = Policy.from_dict(body.get("policy"))
            except PolicyError as e:
                bad(seq, "bad_policy", f"the logged policy is not valid: {e}")
                continue
            if policy.digest != body.get("digest") or policy.version != body.get("version"):
                bad(seq, "policy_mismatch", "the logged policy does not match its logged version and digest")
            policies[policy.digest] = active = policy
            continue

        if type_ == "action.proposed":
            proposals[seq] = row
            continue

        if type_ == "decision.recorded":
            prop = proposals.pop(body.get("proposal_seq"), None)
            if prop is None or prop["seq"] != seq - 1 or prop["action_id"] != action_id:
                bad(seq, "orphan_decision", "the decision does not follow the proposal it names")
                continue
            recorded = {k: v for k, v in body.items() if k != "proposal_seq"}
            pbody = json.loads(prop["body"])
            stored_action = None
            if "action" in pbody:
                try:
                    act = m.parse_action(pbody["action"])
                except MalformedAction as e:
                    bad(seq, "decision_mismatch", f"the logged action cannot be read ({e.reason})")
                    continue
                if act.hash != pbody.get("action_hash"):
                    bad(prop["seq"], "action_hash_mismatch", "the logged action does not match its logged hash")
                if act.idempotency_key in keys and keys[act.idempotency_key] != act.hash:
                    expected = key_reuse_decision(act, active)
                elif active is None:
                    _, expected = evaluate_raw(None, pbody["action"])
                else:
                    expected = active.evaluate(act)
                    stored_action = act
            elif "raw" in pbody:
                _, expected = evaluate_raw(active, pbody["raw"])
            else:
                report.decisions_not_rederivable += 1
                if recorded.get("outcome") != "deny" or recorded.get("rule_id") not in UNREADABLE_RULES:
                    bad(seq, "decision_mismatch", "an unreadable proposal must be denied by a built-in rule")
                continue
            report.decisions_checked += 1
            if expected.to_dict() != recorded:
                bad(seq, "decision_mismatch",
                    f"the log records {recorded.get('outcome')} by {recorded.get('rule_id')} under policy "
                    f"{recorded.get('policy_version')}, but evaluating the logged action with the logged policy gives "
                    f"{expected.outcome} by {expected.rule_id} under policy {expected.policy_version}")
            if stored_action is None:
                if action_id is not None:
                    bad(seq, "illegal_step", "a refused proposal must not create an action")
                continue
            want_id = "act-" + sha256_hex(stored_action.idempotency_key)[:16]
            if action_id != want_id:
                bad(seq, "illegal_step", f"the action id should be {want_id}")
                continue
            keys[stored_action.idempotency_key] = stored_action.hash
            actions[action_id] = {
                "state": {"allow": "allowed", "hold": "held", "deny": "denied"}[expected.outcome],
                "hash": stored_action.hash, "digest": expected.policy_digest, "agent": stored_action.agent,
                "key": stored_action.idempotency_key, "ttl": expected.hold_ttl_seconds, "decided_at": ts,
                "request": None, "starts": 0, "outcome": expected.outcome, "rule_id": expected.rule_id,
            }
            continue

        if type_ in ("execution.refused", "approval.refused") and action_id is None:
            continue  # an attempt that named nothing the gate knows
        if type_ not in audit.EVENT_TYPES:
            bad(seq, "unknown_event", f"unknown event type `{type_}`")
            continue
        a = actions.get(action_id) if action_id else None
        if a is None:
            bad(seq, "illegal_step", f"`{type_}` refers to an action the log never decided")
            continue
        state, req = a["state"], a["request"]
        policy = policies.get(a["digest"])
        current = active is not None and active.digest == a["digest"]

        def step(ok: bool, why: str, new_state: str | None = None) -> None:
            if not ok:
                bad(seq, "illegal_step", f"`{type_}` on {action_id} in state `{state}`: {why}")
            if new_state is not None:
                a["state"] = new_state  # follow what the log claims, so one bad step is reported once

        def human(name: Any) -> bool:
            return (isinstance(name, str) and policy is not None and policy.is_approver(name)
                    and not policy.is_agent(name) and norm_id(name) != norm_id(a["agent"]))

        if type_ == "proposal.repeated":
            step(body.get("action_hash") == a["hash"], "the repeated proposal is not the same action")
        elif type_ == "hold.created":
            want_expiry = iso(parse_iso(a["decided_at"]) + timedelta(seconds=a["ttl"] or 0))
            step(state == "held" and req is None and ts == a["decided_at"] and body.get("action_hash") == a["hash"]
                 and body.get("policy_digest") == a["digest"] and body.get("requested_by") == a["agent"]
                 and body.get("expires_at") == want_expiry,
                 "a hold must directly follow a hold decision, bound to that action and policy, with the policy's expiry")
            a["request"] = {"id": body.get("request_id"), "expires_at": body.get("expires_at"), "status": "pending"}
        elif type_ in ("approval.granted", "approval.denied"):
            step(state == "held" and req is not None and ts < req["expires_at"] and current and human(body.get("by"))
                 and body.get("action_hash") == a["hash"] and body.get("policy_digest") == a["digest"],
                 "a request can be decided only while pending and unexpired, under the policy it was made under, by a "
                 "named approver who is not an agent, for the exact action",
                 "approved" if type_ == "approval.granted" else "rejected")
        elif type_ == "hold.expired":
            step(state in ("held", "approved") and req is not None and ts >= req["expires_at"],
                 "only a pending or unused approved request can expire, and only at or after its expiry", "expired")
        elif type_ == "authority.voided":
            step(state in ("allowed", "held", "approved") and not current,
                 "authority is voided only when the policy has changed and the action has not run", "voided")
        elif type_ == "execution.started":
            a["starts"] += 1
            authorised = state == "allowed" or (state == "approved" and req is not None and ts < req["expires_at"])
            step(authorised and current and a["starts"] == 1 and body.get("action_hash") == a["hash"],
                 "an action starts once, only when allowed or approved and unexpired, under the current policy, "
                 "for the exact action", "executing")
        elif type_ in ("execution.succeeded", "execution.failed"):
            step(state == "executing", "a result needs a recorded start", type_.split(".")[1])
        elif type_ in ("execution.reconciled", "execution.abandoned"):
            by = body.get("by")
            ok_by = isinstance(by, str) and active is not None and active.is_approver(by) and not active.is_agent(by)
            step(state == "executing" and ok_by, "only a named approver can close a started action",
                 "succeeded" if type_ == "execution.reconciled" else "abandoned")
        # approval.refused, execution.refused, execution.blocked: recorded attempts, no state change

    for seq, prop in proposals.items():
        bad(seq, "missing_decision", "a proposal has no recorded decision")
    for action_id, a in actions.items():
        if a["state"] == "held" and a["request"] is None:
            bad(None, "illegal_step", f"{action_id} is held but the log has no approval request for it")
    report.actions = {k: v["state"] for k, v in actions.items()}
    _compare_tables(conn, actions, policies, report)
    return report


def _compare_tables(conn: sqlite3.Connection, actions: dict[str, dict[str, Any]], policies: dict[str, Policy],
                    report: ReplayReport) -> None:
    def bad(detail: str) -> None:
        report.problems.append(Problem(None, "state_disagrees_with_log", detail))

    table = {r["action_id"]: r for r in conn.execute("SELECT * FROM actions")}
    for action_id, a in actions.items():
        row = table.pop(action_id, None)
        if row is None:
            bad(f"{action_id} is in the log but not in the actions table")
            continue
        for col, want in (("state", a["state"]), ("action_hash", a["hash"]), ("outcome", a["outcome"]),
                          ("rule_id", a["rule_id"]), ("policy_digest", a["digest"])):
            if row[col] != want:
                bad(f"{action_id}: the actions table says {col}={row[col]!r}, the log says {want!r}")
    for action_id in table:
        bad(f"{action_id} is in the actions table but the log never decided it")

    approvals = {r["action_id"]: r for r in conn.execute("SELECT * FROM approvals")}
    executions = {r["action_id"]: r for r in conn.execute("SELECT * FROM executions")}
    for action_id, a in actions.items():
        req, has = approvals.pop(action_id, None), a["request"] is not None
        if has != (req is not None):
            bad(f"{action_id}: the approvals table and the log disagree on whether a request exists")
        elif req is not None:
            want = APPROVAL_STATUS.get(a["state"], "approved")
            if req["status"] != want:
                bad(f"{action_id}: the approvals table says status={req['status']!r}, the log says {want!r}")
        ex, want_state = executions.pop(action_id, None), EXECUTION_STATE.get(a["state"])
        if (ex["state"] if ex is not None else None) != want_state:
            bad(f"{action_id}: the executions table says {ex['state'] if ex is not None else None!r}, the log says {want_state!r}")
    for action_id in list(approvals) + list(executions):
        bad(f"{action_id} has an approval or execution row the log does not explain")

    stored = {r["digest"] for r in conn.execute("SELECT digest FROM policies")}
    if stored != set(policies):
        bad("the policies table and the policies in the log are not the same set")
