from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from gatehouse import fixtures
from gatehouse.engine import Gatehouse
from gatehouse.executors import FakeExecutor
from gatehouse.store import connect

T0 = datetime(2026, 12, 24, 22, 0, 0, tzinfo=UTC)
DANA = "dana.okafor@example.com"
LUIS = "luis.ferreira@example.com"
G2 = "g2-lead-triage-crew"
G4 = "g4-intake-desk"


def at(minutes: float = 0, seconds: float = 0) -> datetime:
    """A fixed test time: T0 plus an offset. No test reads the clock."""
    return T0 + timedelta(minutes=minutes, seconds=seconds)


def scenario_action(name: str, **changes) -> dict:
    """A fresh copy of a packaged scenario's action, optionally with fields replaced."""
    action = copy.deepcopy(fixtures.scenario(name)["action"])
    action.update(changes)
    return action


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def gate(conn) -> Gatehouse:
    g = Gatehouse(conn)
    g.load_policy(fixtures.demo_policy(), at(0))
    return g


@pytest.fixture
def fake() -> FakeExecutor:
    return FakeExecutor()


def event_types(conn, action_id: str | None = None) -> list[str]:
    rows = conn.execute("SELECT type, action_id FROM events ORDER BY seq").fetchall()
    return [r["type"] for r in rows if action_id is None or r["action_id"] == action_id]
