"""INV-13: no wall clock in the engine; `now` is an argument, timezone-aware, and never runs backwards."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gatehouse import audit, fixtures
from gatehouse.engine import Gatehouse
from gatehouse.errors import ClockError
from gatehouse.replay import replay

from .conftest import DANA, at, scenario_action

SRC = Path(__file__).resolve().parents[1] / "src" / "gatehouse"
CLOCK_CALLS = {"now", "utcnow", "today", "time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "localtime",
               "gmtime", "ctime", "fromtimestamp"}


@pytest.mark.inv("INV-13")
def test_only_the_cli_reads_the_clock():
    offenders = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name == "time" for a in node.names):
                offenders.append(f"{path.name}: imports time")
            if isinstance(node, ast.ImportFrom) and node.module == "time":
                offenders.append(f"{path.name}: imports from time")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CLOCK_CALLS:
                if path.name != "cli.py":
                    offenders.append(f"{path.name}:{node.lineno}: calls .{node.func.attr}()")
    assert offenders == []
    cli = (SRC / "cli.py").read_text(encoding="utf-8")
    assert cli.count("datetime.now(") == 1  # one place, at the edge


@pytest.mark.inv("INV-13")
@pytest.mark.parametrize("bad", [datetime(2026, 12, 24, 22, 0, 0), "2026-12-24T22:00:00Z", None, 1798000000])
def test_now_must_be_a_timezone_aware_datetime(conn, fake, bad):
    gate = Gatehouse(conn)
    with pytest.raises(ClockError):
        gate.load_policy(fixtures.demo_policy(), bad)
    gate.load_policy(fixtures.demo_policy(), at(0))
    action = scenario_action("refund-large")
    for call in (lambda: gate.propose(action, bad), lambda: gate.approve("req-x", DANA, bad),
                 lambda: gate.deny("req-x", DANA, bad), lambda: gate.execute(action, fake, bad),
                 lambda: gate.expire_due(bad), lambda: gate.reconcile("k", DANA, fake, bad)):
        with pytest.raises((ClockError, TypeError)):
            call()
    assert len(audit.read_events(conn)) == 1 and fake.count() == 0


@pytest.mark.inv("INV-13")
def test_time_cannot_run_backwards(gate, fake):
    action = scenario_action("refund-large")
    p = gate.propose(action, at(10))
    for call in (lambda: gate.approve(p.request_id, DANA, at(9)),       # an approval dated before the hold existed
                 lambda: gate.propose(scenario_action("g4-book"), at(9)),
                 lambda: gate.execute(action, fake, at(9)),
                 lambda: gate.deny(p.request_id, DANA, at(9))):
        with pytest.raises(ClockError, match="earlier than the last event"):
            call()
    assert gate.action(p.action_id)["state"] == "held" and gate.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1
    assert gate.approve(p.request_id, DANA, at(10)).ok  # the same instant is fine
    assert replay(gate.conn).ok


@pytest.mark.inv("INV-13")
def test_time_zones_are_normalised_so_expiry_is_the_same_instant_everywhere(gate):
    central = timezone(timedelta(hours=-6))
    action = scenario_action("refund-large")
    p = gate.propose(action, at(1).astimezone(central))
    assert p.expires_at == "2026-12-24T22:16:00.000000Z"
    tokyo = timezone(timedelta(hours=9))
    assert gate.approve(p.request_id, DANA, at(16).astimezone(tokyo)).code == "expired"


@pytest.mark.inv("INV-13")
def test_the_same_inputs_at_the_same_times_give_the_same_log(conn):
    from gatehouse.store import connect

    def run(c):
        g = Gatehouse(c)
        g.load_policy(fixtures.demo_policy(), at(0))
        for i, s in enumerate(fixtures.scenarios()):
            g.propose(dict(s["action"]), at(1, i))
        return audit.head(c)

    other = connect(":memory:")
    assert run(conn) == run(other)
    other.close()
