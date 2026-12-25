"""Actions and decisions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from gatehouse.canonical import canonical, sha256_hex
from gatehouse.errors import MalformedAction

TIERS = ("read", "reversible_write", "reaches_people", "irreversible")
OUTCOMES = ("allow", "hold", "deny")
SEVERITY = {"allow": 0, "hold": 1, "deny": 2}

ACTION_FIELDS = ("agent", "tool", "action", "effect", "payload", "idempotency_key")
MAX_RAW_CHARS = 64 * 1024
MAX_NAME_CHARS = 200

# Built-in rule ids. Policy rule ids may not start with "GH-".
GH_NO_POLICY = "GH-NO-POLICY"
GH_UNPARSEABLE = "GH-UNPARSEABLE"
GH_OVERSIZE = "GH-OVERSIZE"
GH_MALFORMED = "GH-MALFORMED"
GH_UNKNOWN_AGENT = "GH-UNKNOWN-AGENT"
GH_UNKNOWN_TOOL = "GH-UNKNOWN-TOOL"
GH_UNKNOWN_ACTION = "GH-UNKNOWN-ACTION"
GH_EFFECT_MISMATCH = "GH-EFFECT-MISMATCH"
GH_CONDITION_ERROR = "GH-CONDITION-ERROR"
GH_NO_RULE = "GH-NO-RULE"
GH_KEY_REUSE = "GH-KEY-REUSE"


@dataclass(frozen=True)
class Action:
    agent: str
    tool: str
    action: str
    effect: str
    payload: dict[str, Any]
    idempotency_key: str

    def to_dict(self) -> dict[str, Any]:
        return {"agent": self.agent, "tool": self.tool, "action": self.action, "effect": self.effect,
                "payload": self.payload, "idempotency_key": self.idempotency_key}

    @property
    def hash(self) -> str:
        """The action hash an approval is bound to: every field, payload included."""
        return sha256_hex(canonical(self.to_dict()))


@dataclass(frozen=True)
class Decision:
    outcome: str
    rule_id: str
    reason: str
    policy_version: str | None
    policy_digest: str | None
    hold_ttl_seconds: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "rule_id": self.rule_id, "reason": self.reason,
                "policy_version": self.policy_version, "policy_digest": self.policy_digest,
                "hold_ttl_seconds": self.hold_ttl_seconds}


def parse_action(raw: Any) -> Action:
    """Read a proposal. Anything that is not exactly an action raises MalformedAction (which is a deny)."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise MalformedAction(GH_UNPARSEABLE, "the proposal is not valid UTF-8") from e
    if isinstance(raw, str):
        if len(raw) > MAX_RAW_CHARS:
            raise MalformedAction(GH_OVERSIZE, f"the proposal is larger than {MAX_RAW_CHARS} characters")
        try:
            raw = json.loads(raw, parse_constant=_no_constants)
        except (ValueError, RecursionError) as e:
            raise MalformedAction(GH_UNPARSEABLE, "the proposal is not valid JSON") from e
    if not isinstance(raw, dict):
        raise MalformedAction(GH_MALFORMED, "the proposal is not a JSON object")
    missing = [f for f in ACTION_FIELDS if f not in raw]
    if missing:
        raise MalformedAction(GH_MALFORMED, f"the proposal is missing: {', '.join(missing)}")
    extra = sorted(str(k) for k in raw if k not in ACTION_FIELDS)
    if extra:
        raise MalformedAction(GH_MALFORMED, f"the proposal has unknown fields: {', '.join(extra)}")
    for f in ("agent", "tool", "action", "effect", "idempotency_key"):
        v = raw[f]
        if not isinstance(v, str) or not v.strip() or v != v.strip() or len(v) > MAX_NAME_CHARS:
            raise MalformedAction(GH_MALFORMED, f"`{f}` must be a non-empty string without surrounding spaces, "
                                                f"at most {MAX_NAME_CHARS} characters")
    if raw["effect"] not in TIERS:
        raise MalformedAction(GH_MALFORMED, f"`effect` must be one of: {', '.join(TIERS)}")
    if not isinstance(raw["payload"], dict):
        raise MalformedAction(GH_MALFORMED, "`payload` must be a JSON object")
    try:
        text = canonical(raw["payload"])
    except (ValueError, TypeError, RecursionError) as e:
        raise MalformedAction(GH_MALFORMED, "`payload` cannot be written as canonical JSON") from e
    if len(text) > MAX_RAW_CHARS:
        raise MalformedAction(GH_OVERSIZE, f"`payload` is larger than {MAX_RAW_CHARS} characters")
    # Round-trip through canonical JSON so the stored payload is plain data and nothing else.
    return Action(agent=raw["agent"], tool=raw["tool"], action=raw["action"], effect=raw["effect"],
                  payload=json.loads(text), idempotency_key=raw["idempotency_key"])


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")
