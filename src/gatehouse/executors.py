"""A fake tool executor. It touches nothing outside this process (and, if asked, one local JSON file).

It deliberately does NOT de-duplicate by idempotency key: every call is counted, so a test can prove that it is
the engine, not the tool, that prevents a second execution.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gatehouse.model import Action

ID_PREFIX = {
    ("hubspot", "create_note"): "note",
    ("calendar", "book_slot"): "booking",
    ("outbox", "send_follow_up"): "out",
    ("outbox", "send_booking_confirmation"): "out",
    ("outbox", "send_owner_alert"): "out",
    ("billing", "issue_refund"): "refund",
}


class ToolFailure(RuntimeError):
    """What the fake raises when a test asks a call to fail."""


class FakeExecutor:
    def __init__(self, world_path: str | Path | None = None, fail_keys: set[str] | None = None) -> None:
        self.world_path = Path(world_path) if world_path else None
        self.fail_keys = fail_keys or set()
        self.calls: list[dict[str, Any]] = []
        if self.world_path and self.world_path.exists():
            self.calls = json.loads(self.world_path.read_text(encoding="utf-8"))

    def execute(self, action: Action) -> dict[str, Any]:
        if action.idempotency_key in self.fail_keys:
            raise ToolFailure(f"the fake {action.tool}.{action.action} was told to fail")
        n = len(self.calls) + 1
        result: dict[str, Any] = {"fake": True, "tool": action.tool, "action": action.action, "call_number": n,
                                  "status": "done_in_fake_only"}
        prefix = ID_PREFIX.get((action.tool, action.action))
        if prefix:
            result["id"] = f"{prefix}-{n}"
        self.calls.append({"idempotency_key": action.idempotency_key, "tool": action.tool, "action": action.action,
                           "payload": action.payload, "result": result})
        if self.world_path:
            self.world_path.write_text(json.dumps(self.calls, indent=2), encoding="utf-8")
        return result

    def lookup(self, idempotency_key: str) -> dict[str, Any] | None:
        for call in self.calls:
            if call["idempotency_key"] == idempotency_key:
                return call["result"]
        return None

    def count(self, idempotency_key: str | None = None) -> int:
        """How many times the tool was really called (for one key, or in all)."""
        return sum(1 for c in self.calls if idempotency_key is None or c["idempotency_key"] == idempotency_key)
