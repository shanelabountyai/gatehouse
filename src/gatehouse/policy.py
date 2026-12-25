"""The policy model: rules as versioned data, and a deterministic, fail-closed evaluation.

A policy document:

    {
      "version": "1",
      "default_hold_ttl_seconds": 3600,
      "agents": ["g2-lead-triage-crew"],
      "approvers": ["dana.okafor"],
      "tools": {"hubspot": {"create_note": "reversible_write"}},
      "rules": [
        {"id": "R-1", "agent": "*", "tool": "hubspot", "action": "create_note",
         "when": [{"field": "contact_email", "op": "ends_with", "value": "@example.com"}],
         "decision": "allow", "reason": "Notes on synthetic contacts are allowed."}
      ]
    }

Evaluation, in order; the first that applies decides:
  1. unknown agent, unknown tool, unknown action, declared tier differs from the catalogue -> deny
  2. a rule for this agent/tool/action has a condition that cannot be evaluated            -> deny
  3. no rule matches                                                                       -> deny
  4. the most restrictive matching rule wins (deny > hold > allow; file order breaks ties)
  5. an allow on an irreversible action is raised to hold
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from gatehouse import model as m
from gatehouse.canonical import canonical, sha256_hex
from gatehouse.errors import MalformedAction, PolicyError
from gatehouse.model import Action, Decision

POLICY_FIELDS = {"version", "default_hold_ttl_seconds", "agents", "approvers", "tools", "rules"}
RULE_FIELDS = {"id", "agent", "tool", "action", "when", "decision", "reason", "hold_ttl_seconds"}
RULE_REQUIRED = {"id", "agent", "tool", "action", "decision", "reason"}
COND_FIELDS = {"field", "op", "value"}

NUMBER_OPS = {"lt", "lte", "gt", "gte"}
EQUALITY_OPS = {"eq", "ne"}
SET_OPS = {"in", "not_in"}
STRING_OPS = {"starts_with", "not_starts_with", "ends_with", "not_ends_with"}
COUNT_OPS = {"count_eq", "count_lt", "count_lte", "count_gt", "count_gte"}
OPS = NUMBER_OPS | EQUALITY_OPS | SET_OPS | STRING_OPS | COUNT_OPS


def norm_id(name: str) -> str:
    """Identities are compared trimmed and case-folded, so 'Dana' cannot approve as a second 'dana'."""
    return name.strip().casefold()


class ConditionError(Exception):
    """A condition could not be evaluated against this payload."""


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _same(a: Any, b: Any) -> bool:
    """Equality that does not let True equal 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def _lookup(payload: dict[str, Any], path: str) -> Any:
    cur: Any = payload
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConditionError(f"the payload has no field `{path}`")
        cur = cur[part]
    return cur


def _check(cond: dict[str, Any], payload: dict[str, Any]) -> bool:
    field, op, want = cond["field"], cond["op"], cond["value"]
    got = _lookup(payload, field)
    if op in NUMBER_OPS:
        if not _is_number(got):
            raise ConditionError(f"`{field}` is not a number")
        return {"lt": got < want, "lte": got <= want, "gt": got > want, "gte": got >= want}[op]
    if op in EQUALITY_OPS:
        if not _is_scalar(got):
            raise ConditionError(f"`{field}` is not a single value")
        return _same(got, want) if op == "eq" else not _same(got, want)
    if op in SET_OPS:
        if not _is_scalar(got):
            raise ConditionError(f"`{field}` is not a single value")
        found = any(_same(got, w) for w in want)
        return found if op == "in" else not found
    if op in STRING_OPS:
        if not isinstance(got, str):
            raise ConditionError(f"`{field}` is not text")
        hit = got.startswith(want) if "starts" in op else got.endswith(want)
        return not hit if op.startswith("not_") else hit
    # count ops
    if not isinstance(got, list):
        raise ConditionError(f"`{field}` is not a list")
    n = len(got)
    return {"count_eq": n == want, "count_lt": n < want, "count_lte": n <= want,
            "count_gt": n > want, "count_gte": n >= want}[op]


@dataclass(frozen=True)
class Policy:
    version: str
    digest: str
    body: dict[str, Any]

    # -- loading ---------------------------------------------------------------------

    @classmethod
    def from_dict(cls, body: Any) -> Policy:
        """Validate a policy document. Anything unexpected is an error: a policy is never half-loaded."""
        if not isinstance(body, dict):
            raise PolicyError("a policy must be a JSON object")
        unknown = set(body) - POLICY_FIELDS
        missing = POLICY_FIELDS - set(body)
        if unknown or missing:
            raise PolicyError(f"policy fields: unknown {sorted(unknown)}, missing {sorted(missing)}")
        version = body["version"]
        if not isinstance(version, str) or not version.strip() or version != version.strip():
            raise PolicyError("`version` must be a non-empty string")
        ttl = body["default_hold_ttl_seconds"]
        if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0:
            raise PolicyError("`default_hold_ttl_seconds` must be a positive whole number")
        agents = cls._names(body["agents"], "agents")
        approvers = cls._names(body["approvers"], "approvers")
        both = {norm_id(a) for a in agents} & {norm_id(a) for a in approvers}
        if both:
            raise PolicyError(f"an identity cannot be both an agent and an approver: {sorted(both)}")
        tools = body["tools"]
        if not isinstance(tools, dict):
            raise PolicyError("`tools` must be an object of tool -> action -> effect tier")
        for tool, actions in tools.items():
            if not isinstance(tool, str) or not tool or tool == "*":
                raise PolicyError(f"bad tool name: {tool!r}")
            if not isinstance(actions, dict) or not actions:
                raise PolicyError(f"tool `{tool}` must list at least one action")
            for name, tier in actions.items():
                if not isinstance(name, str) or not name or name == "*":
                    raise PolicyError(f"bad action name under `{tool}`: {name!r}")
                if tier not in m.TIERS:
                    raise PolicyError(f"`{tool}.{name}`: effect tier must be one of {m.TIERS}")
        rules = body["rules"]
        if not isinstance(rules, list):
            raise PolicyError("`rules` must be a list")
        seen: set[str] = set()
        for i, rule in enumerate(rules):
            cls._check_rule(rule, i, seen, agents, tools)
        try:
            text = canonical(body)
        except (ValueError, TypeError) as e:
            raise PolicyError("the policy cannot be written as canonical JSON") from e
        return cls(version=version, digest=sha256_hex(text), body=body)

    @staticmethod
    def _names(value: Any, what: str) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() and v == v.strip() for v in value):
            raise PolicyError(f"`{what}` must be a list of non-empty names")
        if len({norm_id(v) for v in value}) != len(value):
            raise PolicyError(f"`{what}` has a duplicate name (names are compared case-insensitively)")
        return value

    @staticmethod
    def _check_rule(rule: Any, i: int, seen: set[str], agents: list[str], tools: dict[str, Any]) -> None:
        where = f"rule #{i + 1}"
        if not isinstance(rule, dict):
            raise PolicyError(f"{where} must be an object")
        if set(rule) - RULE_FIELDS or RULE_REQUIRED - set(rule):
            raise PolicyError(f"{where}: unknown fields {sorted(set(rule) - RULE_FIELDS)}, "
                              f"missing {sorted(RULE_REQUIRED - set(rule))}")
        rid = rule["id"]
        if not isinstance(rid, str) or not rid.strip() or rid.upper().startswith("GH-"):
            raise PolicyError(f"{where}: `id` must be a non-empty string that does not start with GH-")
        if rid in seen:
            raise PolicyError(f"{where}: duplicate rule id `{rid}`")
        seen.add(rid)
        where = f"rule `{rid}`"
        if rule["agent"] != "*" and rule["agent"] not in agents:
            raise PolicyError(f"{where}: agent `{rule['agent']}` is not in `agents`")
        tool, action = rule["tool"], rule["action"]
        if tool == "*":
            if action != "*":
                raise PolicyError(f"{where}: with tool `*` the action must be `*`")
        elif tool not in tools:
            raise PolicyError(f"{where}: tool `{tool}` is not in `tools`")
        elif action != "*" and action not in tools[tool]:
            raise PolicyError(f"{where}: action `{action}` is not listed under tool `{tool}`")
        if rule["decision"] not in m.OUTCOMES:
            raise PolicyError(f"{where}: `decision` must be one of {m.OUTCOMES}")
        if not isinstance(rule["reason"], str) or not rule["reason"].strip():
            raise PolicyError(f"{where}: `reason` must be a plain sentence")
        if "hold_ttl_seconds" in rule:
            t = rule["hold_ttl_seconds"]
            if not isinstance(t, int) or isinstance(t, bool) or t <= 0:
                raise PolicyError(f"{where}: `hold_ttl_seconds` must be a positive whole number")
        when = rule.get("when", [])
        if not isinstance(when, list):
            raise PolicyError(f"{where}: `when` must be a list of conditions")
        for cond in when:
            if not isinstance(cond, dict) or set(cond) != COND_FIELDS:
                raise PolicyError(f"{where}: a condition needs exactly `field`, `op`, `value`")
            op, value = cond["op"], cond["value"]
            if not isinstance(cond["field"], str) or not cond["field"]:
                raise PolicyError(f"{where}: `field` must be a payload field path")
            if op not in OPS:
                raise PolicyError(f"{where}: unknown op `{op}`; known: {sorted(OPS)}")
            ok = ((op in NUMBER_OPS and _is_number(value))
                  or (op in EQUALITY_OPS and _is_scalar(value))
                  or (op in SET_OPS and isinstance(value, list) and value and all(_is_scalar(v) for v in value))
                  or (op in STRING_OPS and isinstance(value, str) and value != "")
                  or (op in COUNT_OPS and isinstance(value, int) and not isinstance(value, bool) and value >= 0))
            if not ok:
                raise PolicyError(f"{where}: the value for `{op}` on `{cond['field']}` has the wrong type")

    # -- reading ---------------------------------------------------------------------

    @property
    def agents(self) -> list[str]:
        return self.body["agents"]

    @property
    def approvers(self) -> list[str]:
        return self.body["approvers"]

    def is_approver(self, name: str) -> bool:
        return norm_id(name) in {norm_id(a) for a in self.approvers}

    def is_agent(self, name: str) -> bool:
        return norm_id(name) in {norm_id(a) for a in self.agents}

    def _decision(self, outcome: str, rule_id: str, reason: str, ttl: int | None = None) -> Decision:
        return Decision(outcome=outcome, rule_id=rule_id, reason=reason, policy_version=self.version,
                        policy_digest=self.digest, hold_ttl_seconds=ttl if outcome == "hold" else None)

    # -- deciding --------------------------------------------------------------------

    def evaluate(self, action: Action) -> Decision:
        body = self.body
        if action.agent not in body["agents"]:
            return self._decision("deny", m.GH_UNKNOWN_AGENT, f"Agent `{action.agent}` is not known to this policy.")
        if action.tool not in body["tools"]:
            return self._decision("deny", m.GH_UNKNOWN_TOOL, f"Tool `{action.tool}` is not in the policy's catalogue.")
        catalogue = body["tools"][action.tool]
        if action.action not in catalogue:
            return self._decision("deny", m.GH_UNKNOWN_ACTION,
                                  f"Action `{action.tool}.{action.action}` is not in the policy's catalogue.")
        tier = catalogue[action.action]
        if action.effect != tier:
            return self._decision("deny", m.GH_EFFECT_MISMATCH,
                                  f"The action declares effect `{action.effect}` but the catalogue says "
                                  f"`{action.tool}.{action.action}` is `{tier}`.")
        matched: list[dict[str, Any]] = []
        for rule in body["rules"]:
            if rule["agent"] not in ("*", action.agent) or rule["tool"] not in ("*", action.tool) \
                    or rule["action"] not in ("*", action.action):
                continue
            try:
                if all(_check(c, action.payload) for c in rule.get("when", [])):
                    matched.append(rule)
            except ConditionError as e:
                return self._decision("deny", m.GH_CONDITION_ERROR,
                                      f"Rule `{rule['id']}` could not be evaluated: {e}.")
        if not matched:
            return self._decision("deny", m.GH_NO_RULE,
                                  f"No rule covers `{action.tool}.{action.action}` for agent `{action.agent}` "
                                  f"with this payload.")
        rule = max(matched, key=lambda r: m.SEVERITY[r["decision"]])  # max keeps the first of equals
        outcome, reason = rule["decision"], rule["reason"]
        if outcome == "allow" and tier == "irreversible":
            outcome = "hold"
            reason += " Raised to hold: an irreversible action is never allowed without a human."
        return self._decision(outcome, rule["id"], reason,
                              rule.get("hold_ttl_seconds", body["default_hold_ttl_seconds"]))


def evaluate_raw(policy: Policy | None, raw: Any) -> tuple[Action | None, Decision]:
    """Parse and decide. Never raises on bad input: bad input is a deny."""
    version = policy.version if policy else None
    digest = policy.digest if policy else None
    try:
        action = m.parse_action(raw)
    except MalformedAction as e:
        return None, Decision("deny", e.rule_id, e.reason, version, digest)
    if policy is None:
        return action, Decision("deny", m.GH_NO_POLICY, "No policy is loaded.", None, None)
    return action, policy.evaluate(action)


def key_reuse_decision(action: Action, policy: Policy | None) -> Decision:
    return Decision("deny", m.GH_KEY_REUSE,
                    f"Idempotency key `{action.idempotency_key}` already belongs to a different action.",
                    policy.version if policy else None, policy.digest if policy else None)
