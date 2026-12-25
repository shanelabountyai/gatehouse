"""Canonical JSON, hashing and timestamps. One way to serialize, so a hash means one thing."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from gatehouse.errors import ClockError


def canonical(obj: Any) -> str:
    """Sorted keys, no spaces, no NaN or Infinity. Raises ValueError or TypeError on anything else."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def iso(now: datetime) -> str:
    """A timezone-aware datetime as fixed-width UTC text, so text order is time order."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ClockError("`now` must be a timezone-aware datetime")
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
