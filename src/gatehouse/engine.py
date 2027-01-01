"""The gate: propose, approve or deny, execute, expire, reconcile.

Rules the code below keeps (PRD invariants in brackets):
  - every state change is written in the same transaction as the audit event that explains it [INV-11]
  - `now` is always an argument; nothing here reads a clock [INV-13]
  - the tool is called outside any transaction, after the start is committed and before the result is [INV-9]
  - a refusal is a result with a code and a reason, and is logged; it is not an exception
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from gatehouse import audit
from gatehouse import model as m
from gatehouse.canonical import canonical, iso, parse_iso, sha256_hex
from gatehouse.errors import MalformedAction, PolicyError
from gatehouse.model import Action, Decision
from gatehouse.policy import Policy, evaluate_raw, key_reuse_decision, norm_id

FAULT_POINTS = ("before_intent", "after_intent", "after_tool", "after_result")
TERMINAL_WITH_RESULT = ("succeeded", "failed")
DEAD_STATES = {
    "denied": "The action was denied by policy.",
    "rejected": "A human denied the request.",
    "expired": "The approval request expired, which is a denial.",
    "voided": "The policy changed after this action was decided; propose it again with a new idempotency key.",
    "abandoned": "The action was started, not finished, and abandoned at reconciliation; propose it again "
                 "with a new idempotency key.",
}


class Executor(Protocol):
    """What the engine needs from a tool runner."""

    def execute(self, action: Action) -> dict[str, Any]: ...

    def lookup(self, idempotency_key: str) -> dict[str, Any] | None:
        """The result of an earlier call with this key, or None if the tool has no record of one."""
        ...


@dataclass(frozen=True)
class Proposal:
    action_id: str | None
    decision: Decision
    state: str
    request_id: str | None = None
    expires_at: str | None = None
    repeated: bool = False


@dataclass(frozen=True)
class ApprovalResult:
    ok: bool
    code: str
    reason: str
    request_id: str
    action_id: str | None = None


@dataclass(frozen=True)
class ExecutionResult:
    status: str  # executed | failed | already_done | in_flight | refused | reconciled | abandoned
    code: str
    reason: str
    executed: bool  # True only when this call reached the tool
    result: dict[str, Any] | None = None
    action_id: str | None = None


class Gatehouse:
    def __init__(self, conn: sqlite3.Connection, faults: Callable[[str], None] | None = None) -> None:
        self.conn = conn
        self._faults = faults
        self._policy_cache: Policy | None = None

    # -- plumbing ----------------------------------------------------------------------

    @contextmanager
    def _tx(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    def _fault(self, point: str) -> None:
        if self._faults is not None:
            self._faults(point)

    def _event(self, ts: str, type_: str, action_id: str | None, body: dict[str, Any]) -> int:
        return audit.append(self.conn, ts=ts, type_=type_, action_id=action_id, body=body)

    def active_policy(self) -> Policy | None:
        row = self.conn.execute("SELECT digest, body FROM policies ORDER BY loaded_seq DESC LIMIT 1").fetchone()
        if row is None:
            return None
        if self._policy_cache is None or self._policy_cache.digest != row["digest"]:
            self._policy_cache = Policy.from_dict(json.loads(row["body"]))
        return self._policy_cache

    def _set_state(self, action_id: str, state: str) -> None:
        self.conn.execute("UPDATE actions SET state = ? WHERE action_id = ?", (state, action_id))

    # -- policy ------------------------------------------------------------------------

    def load_policy(self, body: Any, now: datetime) -> Policy:
        """Validate and activate a policy. Work decided under an older policy and not yet run is voided."""
        ts = iso(now)
        policy = Policy.from_dict(body)
        with self._tx():
            same = self.conn.execute("SELECT digest FROM policies WHERE version = ?", (policy.version,)).fetchone()
            if same is not None:
                if same["digest"] == policy.digest:
                    return policy
                raise PolicyError(f"policy version `{policy.version}` is already loaded with different content; "
                                  f"a changed policy needs a new version")
            seq = self._event(ts, "policy.loaded", None,
                              {"version": policy.version, "digest": policy.digest, "policy": policy.body})
            self.conn.execute("INSERT INTO policies (digest, version, body, loaded_seq) VALUES (?,?,?,?)",
                              (policy.digest, policy.version, canonical(policy.body), seq))
            stale = self.conn.execute("SELECT action_id, state FROM actions WHERE state IN ('allowed','held','approved') "
                                      "AND policy_digest != ? ORDER BY proposed_at, action_id", (policy.digest,)).fetchall()
            for row in stale:
                self._void(row["action_id"], row["state"], ts, policy.digest)
        self._policy_cache = policy
        return policy

    def _void(self, action_id: str, was: str, ts: str, new_digest: str) -> None:
        self._set_state(action_id, "voided")
        self.conn.execute("UPDATE approvals SET status = 'voided' WHERE action_id = ?", (action_id,))
        self._event(ts, "authority.voided", action_id, {"was": was, "why": "policy_changed", "new_policy_digest": new_digest})

    # -- propose -----------------------------------------------------------------------

    def propose(self, raw: Any, now: datetime) -> Proposal:
        """Decide one proposed action. `raw` is a dict or JSON text. Bad input is a deny, never an exception."""
        ts = iso(now)
        with self._tx():
            policy = self.active_policy()
            action, decision = evaluate_raw(policy, raw)
            if action is None:
                seq = self._event(ts, "action.proposed", None, _raw_record(raw))
                self._event(ts, "decision.recorded", None, {"proposal_seq": seq, **decision.to_dict()})
                return Proposal(None, decision, "denied")
            existing = self.conn.execute("SELECT * FROM actions WHERE idempotency_key = ?",
                                         (action.idempotency_key,)).fetchone()
            if existing is not None and existing["action_hash"] == action.hash:
                self._event(ts, "proposal.repeated", existing["action_id"], {"action_hash": action.hash})
                return self._proposal_from_row(existing, repeated=True)
            if existing is not None:
                decision = key_reuse_decision(action, policy)
                seq = self._event(ts, "action.proposed", None, {"action": action.to_dict(), "action_hash": action.hash})
                self._event(ts, "decision.recorded", None, {"proposal_seq": seq, **decision.to_dict()})
                return Proposal(None, decision, "denied")
            if policy is None:  # parsed fine, but nothing to decide it with: denied, and not stored as an action
                seq = self._event(ts, "action.proposed", None, {"action": action.to_dict(), "action_hash": action.hash})
                self._event(ts, "decision.recorded", None, {"proposal_seq": seq, **decision.to_dict()})
                return Proposal(None, decision, "denied")

            action_id = "act-" + sha256_hex(action.idempotency_key)[:16]
            state = {"allow": "allowed", "hold": "held", "deny": "denied"}[decision.outcome]
            seq = self._event(ts, "action.proposed", action_id, {"action": action.to_dict(), "action_hash": action.hash})
            self._event(ts, "decision.recorded", action_id, {"proposal_seq": seq, **decision.to_dict()})
            self.conn.execute(
                "INSERT INTO actions (action_id, idempotency_key, agent, tool, action, effect, payload, action_hash, "
                "policy_version, policy_digest, outcome, rule_id, reason, state, proposed_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (action_id, action.idempotency_key, action.agent, action.tool, action.action, action.effect,
                 canonical(action.payload), action.hash, policy.version, policy.digest, decision.outcome,
                 decision.rule_id, decision.reason, state, ts))
            request_id = expires_at = None
            if decision.outcome == "hold":
                request_id = "req-" + action_id[4:]
                expires_at = iso(now + timedelta(seconds=decision.hold_ttl_seconds or 0))
                self.conn.execute(
                    "INSERT INTO approvals (request_id, action_id, action_hash, policy_digest, requested_by, created_at, "
                    "expires_at, status) VALUES (?,?,?,?,?,?,?, 'pending')",
                    (request_id, action_id, action.hash, policy.digest, action.agent, ts, expires_at))
                self._event(ts, "hold.created", action_id,
                            {"request_id": request_id, "requested_by": action.agent, "action_hash": action.hash,
                             "policy_digest": policy.digest, "expires_at": expires_at})
            return Proposal(action_id, decision, state, request_id, expires_at)

    def _proposal_from_row(self, row: sqlite3.Row, repeated: bool) -> Proposal:
        req = self.conn.execute("SELECT request_id, expires_at FROM approvals WHERE action_id = ?",
                                (row["action_id"],)).fetchone()
        decision = Decision(row["outcome"], row["rule_id"], row["reason"], row["policy_version"], row["policy_digest"])
        return Proposal(row["action_id"], decision, row["state"], req["request_id"] if req else None,
                        req["expires_at"] if req else None, repeated)

    # -- approval queue ----------------------------------------------------------------

    def pending(self) -> list[dict[str, Any]]:
        """Requests waiting for a human, oldest first. Read-only: it does not expire anything."""
        rows = self.conn.execute(
            "SELECT p.request_id, p.action_id, p.requested_by, p.created_at, p.expires_at, p.action_hash, "
            "a.tool, a.action, a.effect, a.payload, a.rule_id, a.reason, a.idempotency_key "
            "FROM approvals p JOIN actions a USING (action_id) WHERE p.status = 'pending' ORDER BY p.created_at, p.request_id"
        ).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def approve(self, request_id: str, approver: str, now: datetime) -> ApprovalResult:
        return self._decide(request_id, approver, now, grant=True, note=None)

    def deny(self, request_id: str, approver: str, now: datetime, note: str | None = None) -> ApprovalResult:
        return self._decide(request_id, approver, now, grant=False, note=note)

    def _decide(self, request_id: str, approver: str, now: datetime, *, grant: bool, note: str | None) -> ApprovalResult:
        ts = iso(now)
        verb = "approve" if grant else "deny"
        with self._tx():
            req = self.conn.execute("SELECT * FROM approvals WHERE request_id = ?", (request_id,)).fetchone()

            def refuse(code: str, reason: str) -> ApprovalResult:
                action_id = req["action_id"] if req else None
                self._event(ts, "approval.refused", action_id,
                            {"request_id": request_id, "by": str(approver), "attempt": verb, "code": code})
                return ApprovalResult(False, code, reason, request_id, action_id)

            if req is None:
                return refuse("unknown_request", "There is no approval request with that id.")
            if req["status"] != "pending":
                return refuse("not_pending", f"The request is already {req['status']}.")
            if ts >= req["expires_at"]:
                self._expire(req, ts)
                return ApprovalResult(False, "expired", "The request expired, which is a denial.", request_id, req["action_id"])
            policy = self.active_policy()
            if policy is None or policy.digest != req["policy_digest"]:
                self._void(req["action_id"], "held", ts, policy.digest if policy else "")
                return ApprovalResult(False, "policy_changed", DEAD_STATES["voided"], request_id, req["action_id"])
            if not isinstance(approver, str) or not approver.strip():
                return refuse("not_an_approver", "An approver name is required.")
            if norm_id(approver) == norm_id(req["requested_by"]):
                return refuse("self_approval", "The agent that asked cannot decide its own request.")
            if policy.is_agent(approver):
                return refuse("agent_cannot_approve", "An agent identity cannot decide an approval request.")
            if not policy.is_approver(approver):
                return refuse("not_an_approver", f"`{approver}` is not a named approver in the policy.")

            status, state, type_ = ("approved", "approved", "approval.granted") if grant else ("denied", "rejected", "approval.denied")
            self.conn.execute("UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?, note = ? WHERE request_id = ?",
                              (status, approver.strip(), ts, note, request_id))
            self._set_state(req["action_id"], state)
            self._event(ts, type_, req["action_id"],
                        {"request_id": request_id, "by": approver.strip(), "action_hash": req["action_hash"],
                         "policy_digest": req["policy_digest"], "note": note})
            return ApprovalResult(True, status, f"Request {status} by {approver.strip()}.", request_id, req["action_id"])

    def _expire(self, req: sqlite3.Row, ts: str) -> None:
        self.conn.execute("UPDATE approvals SET status = 'expired' WHERE request_id = ?", (req["request_id"],))
        self._set_state(req["action_id"], "expired")
        self._event(ts, "hold.expired", req["action_id"],
                    {"request_id": req["request_id"], "expires_at": req["expires_at"], "was": req["status"]})

    def expire_due(self, now: datetime) -> list[str]:
        """Expire every request whose time has come: pending ones, and approved ones never used. Returns request ids."""
        ts = iso(now)
        with self._tx():
            due = self.conn.execute(
                "SELECT * FROM approvals WHERE expires_at <= ? AND (status = 'pending' OR "
                "(status = 'approved' AND consumed_at IS NULL)) ORDER BY expires_at, request_id", (ts,)).fetchall()
            for req in due:
                self._expire(req, ts)
            return [r["request_id"] for r in due]

    # -- execution ---------------------------------------------------------------------

    def execute(self, raw: Any, executor: Executor, now: datetime) -> ExecutionResult:
        """Run an action that was allowed, or held and approved. Safe to retry: one key runs at most once.

        The caller presents the whole action again; it must be exactly what was decided or approved.
        """
        ts = iso(now)
        self._fault("before_intent")
        with self._tx():
            claim = self._claim(raw, ts)
        if isinstance(claim, ExecutionResult):
            return claim
        action, action_id = claim
        self._fault("after_intent")

        try:
            result = executor.execute(action)
            failure = None
        except Exception as e:  # noqa: BLE001 - whatever the tool raises is recorded as a failed execution
            result, failure = None, f"{type(e).__name__}: {e}"
        self._fault("after_tool")

        with self._tx():
            if failure is not None:
                out = self._finish(action, action_id, ts, "failed", "execution.failed", {"error": failure})
            else:
                out = self._finish(action, action_id, ts, "succeeded", "execution.succeeded", _plain(result))
        self._fault("after_result")
        if failure is not None:
            return ExecutionResult("failed", "failed", f"The tool raised: {failure}", True, out, action_id)
        return ExecutionResult("executed", "succeeded", "Executed once; result recorded.", True, out, action_id)

    def _claim(self, raw: Any, ts: str) -> tuple[Action, str] | ExecutionResult:
        """Inside a transaction: check authority and record the start. Returns the action to run, or a refusal."""
        try:
            action = m.parse_action(raw)
        except MalformedAction as e:
            self._event(ts, "execution.refused", None, {"code": "malformed", "detail": e.reason})
            return ExecutionResult("refused", "malformed", e.reason, False)
        row = self.conn.execute("SELECT * FROM actions WHERE idempotency_key = ?", (action.idempotency_key,)).fetchone()
        if row is None:
            self._event(ts, "execution.refused", None, {"code": "unknown_action", "idempotency_key": action.idempotency_key})
            return ExecutionResult("refused", "unknown_action", "No decided action has this idempotency key; propose it first.", False)
        action_id, state = row["action_id"], row["state"]

        def refuse(code: str, reason: str) -> ExecutionResult:
            self._event(ts, "execution.refused", action_id, {"code": code})
            return ExecutionResult("refused", code, reason, False, None, action_id)

        if action.hash != row["action_hash"]:
            return refuse("payload_changed", "The action presented differs from the one that was decided; "
                                             "a changed action needs a new proposal and a new approval.")
        if state in TERMINAL_WITH_RESULT:
            done = self.conn.execute("SELECT result FROM executions WHERE idempotency_key = ?", (action.idempotency_key,)).fetchone()
            self._event(ts, "execution.blocked", action_id, {"code": "already_done", "state": state})
            return ExecutionResult("already_done", state, "This action already ran; returning the recorded result. "
                                   "It was not executed again.", False, json.loads(done["result"]), action_id)
        if state == "executing":
            self._event(ts, "execution.blocked", action_id, {"code": "in_flight"})
            return ExecutionResult("in_flight", "started_not_finished",
                                   "This action was started and has no recorded result: it is either running now or "
                                   "was interrupted. It will not be executed again; reconcile it.", False, None, action_id)
        if state in DEAD_STATES:
            return refuse(state, DEAD_STATES[state])

        policy = self.active_policy()
        req = self.conn.execute("SELECT * FROM approvals WHERE action_id = ?", (action_id,)).fetchone()
        if req is not None and state in ("held", "approved") and ts >= req["expires_at"]:
            self._expire(req, ts)
            return ExecutionResult("refused", "expired", DEAD_STATES["expired"], False, None, action_id)
        if policy is None or policy.digest != row["policy_digest"]:
            self._void(action_id, state, ts, policy.digest if policy else "")
            return ExecutionResult("refused", "policy_changed", DEAD_STATES["voided"], False, None, action_id)
        if state == "held":
            return refuse("awaiting_approval", "The action is held for a human and has not been approved.")

        via: dict[str, Any]
        if state == "approved":
            if req is None or req["status"] != "approved" or req["consumed_at"] is not None \
                    or req["action_hash"] != action.hash or req["policy_digest"] != policy.digest:
                return refuse("no_valid_approval", "There is no unused approval bound to this exact action and policy.")
            self.conn.execute("UPDATE approvals SET consumed_at = ? WHERE request_id = ?", (ts, req["request_id"]))
            via = {"via": "approval", "request_id": req["request_id"], "approved_by": req["decided_by"]}
        elif state == "allowed":
            via = {"via": "allow", "rule_id": row["rule_id"]}
        else:  # a state this code does not know is not authority to run anything
            return refuse("unknown_state", f"The action is in state `{state}`, which does not permit execution.")

        self.conn.execute("INSERT INTO executions (idempotency_key, action_id, state, started_at) VALUES (?,?, 'started', ?)",
                          (action.idempotency_key, action_id, ts))
        self._set_state(action_id, "executing")
        self._event(ts, "execution.started", action_id,
                    {**via, "action_hash": action.hash, "policy_digest": policy.digest, "idempotency_key": action.idempotency_key})
        return action, action_id

    def _finish(self, action: Action, action_id: str, ts: str, state: str, type_: str, result: dict[str, Any]) -> dict[str, Any]:
        self.conn.execute("UPDATE executions SET state = ?, finished_at = ?, result = ? WHERE idempotency_key = ?",
                          (state, ts, canonical(result), action.idempotency_key))
        self._set_state(action_id, state)
        self._event(ts, type_, action_id, {"result": result})
        return result

    def reconcile(self, idempotency_key: str, by: str, executor: Executor, now: datetime,
                  stale_after_seconds: int = 300) -> ExecutionResult:
        """Close an action that was started and never finished, without ever calling the tool again.

        A named approver asks the tool whether the key ran. If it did, the tool's result is recorded. If the tool has
        no record, the action is abandoned and must be proposed again under a new key.
        """
        ts = iso(now)
        with self._tx():
            row = self.conn.execute("SELECT a.action_id, a.state, e.started_at FROM actions a LEFT JOIN executions e "
                                    "USING (idempotency_key) WHERE a.idempotency_key = ?", (idempotency_key,)).fetchone()
            if row is None:
                return ExecutionResult("refused", "unknown_action", "No action has this idempotency key.", False)
            action_id = row["action_id"]

            def refuse(code: str, reason: str) -> ExecutionResult:
                self._event(ts, "execution.refused", action_id, {"code": code, "attempt": "reconcile", "by": str(by)})
                return ExecutionResult("refused", code, reason, False, None, action_id)

            policy = self.active_policy()
            if policy is None or not isinstance(by, str) or not policy.is_approver(by) or policy.is_agent(by):
                return refuse("not_an_approver", "Only a named approver can reconcile an interrupted action.")
            if row["state"] != "executing":
                return refuse("not_in_flight", f"The action is `{row['state']}`; there is nothing to reconcile.")
            if now < parse_iso(row["started_at"]) + timedelta(seconds=stale_after_seconds):
                return refuse("too_soon", f"The action started less than {stale_after_seconds} seconds ago and may "
                                          f"still be running.")
            found = executor.lookup(idempotency_key)
            if found is not None:
                result = _plain(found)
                self.conn.execute("UPDATE executions SET state = 'succeeded', finished_at = ?, result = ? "
                                  "WHERE idempotency_key = ?", (ts, canonical(result), idempotency_key))
                self._set_state(action_id, "succeeded")
                self._event(ts, "execution.reconciled", action_id, {"by": by.strip(), "result": result})
                return ExecutionResult("reconciled", "succeeded", "The tool had already run this key; its result is "
                                       "now recorded. Nothing was executed again.", False, result, action_id)
            self.conn.execute("UPDATE executions SET state = 'abandoned', finished_at = ? WHERE idempotency_key = ?",
                              (ts, idempotency_key))
            self._set_state(action_id, "abandoned")
            self._event(ts, "execution.abandoned", action_id, {"by": by.strip()})
            return ExecutionResult("abandoned", "abandoned", DEAD_STATES["abandoned"], False, None, action_id)

    # -- reading -----------------------------------------------------------------------

    def action(self, action_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM actions WHERE action_id = ?", (action_id,)).fetchone()
        return {**dict(row), "payload": json.loads(row["payload"])} if row else None

    def action_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM actions WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        return {**dict(row), "payload": json.loads(row["payload"])} if row else None


def _raw_record(raw: Any) -> dict[str, Any]:
    """What the log keeps of a proposal that could not be read: the text if it is small, else its hash."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"unreadable": "bytes"}
    if isinstance(raw, str):
        if len(raw) > m.MAX_RAW_CHARS:
            return {"raw_sha256": sha256_hex(raw), "raw_chars": len(raw)}
        return {"raw": raw}
    try:
        text = canonical(raw)
    except (ValueError, TypeError, RecursionError):
        return {"unreadable": type(raw).__name__}
    if len(text) > m.MAX_RAW_CHARS:
        return {"raw_sha256": sha256_hex(text), "raw_chars": len(text)}
    return {"raw": text}


def _plain(result: Any) -> dict[str, Any]:
    """A tool result as plain JSON. A result that cannot be stored is recorded as such, not dropped."""
    try:
        data = json.loads(canonical(result))
    except (ValueError, TypeError, RecursionError):
        return {"unstorable_result": type(result).__name__}
    return data if isinstance(data, dict) else {"value": data}
