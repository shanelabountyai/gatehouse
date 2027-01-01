"""Errors the engine raises. Refusals of a proposal, approval or execution are results, not exceptions."""

from __future__ import annotations


class GatehouseError(Exception):
    """Base class."""


class PolicyError(GatehouseError):
    """A policy document is invalid, or a version is being reloaded with different content."""


class ClockError(GatehouseError):
    """`now` is not timezone-aware, or is earlier than the last event in the log."""


class MalformedAction(GatehouseError):
    """A proposal that cannot be read as an action. Carries the built-in rule id that denies it."""

    def __init__(self, rule_id: str, reason: str) -> None:
        super().__init__(reason)
        self.rule_id = rule_id
        self.reason = reason


class SimulatedCrash(BaseException):
    """Raised by a test's fault hook to stand in for the process dying. Not an Exception on purpose:
    nothing in the engine may catch it and carry on."""
