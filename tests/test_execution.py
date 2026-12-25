"""P1-3: idempotent execution. INV-9 intent before, result after, crash-safe. INV-10 one key, at most one execution."""

from __future__ import annotations

import threading

import pytest

from gatehouse import fixtures
from gatehouse.engine import FAULT_POINTS, Gatehouse
from gatehouse.errors import SimulatedCrash
from gatehouse.executors import FakeExecutor
from gatehouse.replay import replay
from gatehouse.store import connect

from .conftest import DANA, G4, at, event_types, scenario_action

ALLOWED = "g2-triage-note"
HELD = "refund-large"


def crash_at(point: str):
    def fault(p: str) -> None:
        if p == point:
            raise SimulatedCrash(point)
    return fault


@pytest.fixture
def db(tmp_path):
    """A database file, so that a 'restarted process' (a new connection) sees what the 'dead' one committed."""
    path = tmp_path / "gate.sqlite"
    conn = connect(path)
    Gatehouse(conn).load_policy(fixtures.demo_policy(), at(0))
    conn.close()
    return path


def prepared(db, name: str) -> dict:
    """Propose the scenario (and approve it if held), then close: the action is ready to execute."""
    conn = connect(db)
    gate = Gatehouse(conn)
    action = scenario_action(name)
    p = gate.propose(action, at(1))
    if p.decision.outcome == "hold":
        assert gate.approve(p.request_id, DANA, at(2)).ok
    conn.close()
    return action


# -- INV-9 --------------------------------------------------------------------------------


@pytest.mark.inv("INV-9")
def test_the_start_is_committed_before_the_tool_is_called_and_the_result_after(gate):
    action = scenario_action(ALLOWED)
    p = gate.propose(action, at(1))
    seen = {}

    class Spy(FakeExecutor):
        def execute(self, a):
            seen["in_transaction"] = gate.conn.in_transaction
            seen["events"] = event_types(gate.conn, p.action_id)
            seen["state"] = gate.action(p.action_id)["state"]
            seen["execution"] = dict(gate.conn.execute("SELECT state, result FROM executions").fetchone())
            return super().execute(a)

    assert gate.execute(action, Spy(), at(2)).status == "executed"
    assert seen == {"in_transaction": False, "state": "executing", "execution": {"state": "started", "result": None},
                    "events": ["action.proposed", "decision.recorded", "execution.started"]}
    assert event_types(gate.conn, p.action_id)[-1] == "execution.succeeded"
    assert gate.action(p.action_id)["state"] == "succeeded"


@pytest.mark.inv("INV-9")
@pytest.mark.parametrize("scenario", [ALLOWED, HELD])
@pytest.mark.parametrize("point", FAULT_POINTS)
def test_a_retry_after_a_crash_at_any_point_never_executes_twice(db, scenario, point):
    action = prepared(db, scenario)
    key = action["idempotency_key"]
    tool = FakeExecutor()  # the outside world: it survives the crash

    conn = connect(db)
    with pytest.raises(SimulatedCrash):
        Gatehouse(conn, faults=crash_at(point)).execute(action, tool, at(3))
    conn.close()  # the process is gone

    calls_at_crash = tool.count(key)
    assert calls_at_crash == {"before_intent": 0, "after_intent": 0, "after_tool": 1, "after_result": 1}[point]

    conn = connect(db)  # a new process
    gate = Gatehouse(conn)
    retries = [gate.execute(action, tool, at(4 + i)) for i in range(3)]
    assert tool.count(key) <= 1, "the tool was called twice"

    if point == "before_intent":  # nothing had been recorded: the first retry is the one execution
        assert [r.status for r in retries] == ["executed", "already_done", "already_done"]
        assert tool.count(key) == 1
    elif point == "after_result":  # everything had been recorded: retries get the recorded result
        assert [r.status for r in retries] == ["already_done"] * 3
        assert retries[0].result == tool.lookup(key) and tool.count(key) == 1
    else:  # started, no result: the engine cannot know, so it refuses to run it again
        assert [(r.status, r.executed) for r in retries] == [("in_flight", False)] * 3
        assert tool.count(key) == calls_at_crash
        assert gate.action_by_key(key)["state"] == "executing"
    report = replay(conn)
    assert report.ok, [str(p) for p in report.problems]
    conn.close()


@pytest.mark.inv("INV-9")
@pytest.mark.parametrize("point, outcome, calls", [("after_intent", "abandoned", 0), ("after_tool", "reconciled", 1)])
def test_a_named_human_reconciles_an_interrupted_action_without_running_it_again(db, point, outcome, calls):
    action = prepared(db, HELD)
    key = action["idempotency_key"]
    tool = FakeExecutor()
    conn = connect(db)
    with pytest.raises(SimulatedCrash):
        Gatehouse(conn, faults=crash_at(point)).execute(action, tool, at(3))
    conn.close()

    conn = connect(db)
    gate = Gatehouse(conn)
    assert gate.reconcile(key, DANA, tool, at(4)).code == "too_soon"             # it may still be running
    assert gate.reconcile(key, G4, tool, at(30)).code == "not_an_approver"       # not the agent itself
    assert gate.reconcile(key, "mallory@example.com", tool, at(30)).code == "not_an_approver"
    assert gate.reconcile("no-such-key", DANA, tool, at(30)).code == "unknown_action"
    r = gate.reconcile(key, DANA, tool, at(30))
    assert (r.status, r.executed) == (outcome, False)
    assert tool.count(key) == calls, "reconcile must never call the tool"
    after = gate.execute(action, tool, at(31))
    if outcome == "reconciled":
        assert r.result == tool.lookup(key)
        assert (after.status, after.result) == ("already_done", r.result)
    else:
        assert (after.status, after.code) == ("refused", "abandoned")
    assert tool.count(key) == calls
    assert gate.reconcile(key, DANA, tool, at(40)).code == "not_in_flight"
    assert replay(conn).ok
    conn.close()


@pytest.mark.inv("INV-9")
def test_a_tool_failure_is_recorded_and_is_not_retried_under_the_same_key(gate):
    action = scenario_action(ALLOWED)
    p = gate.propose(action, at(1))
    tool = FakeExecutor(fail_keys={action["idempotency_key"]})
    r = gate.execute(action, tool, at(2))
    assert (r.status, r.code, r.executed) == ("failed", "failed", True) and "ToolFailure" in r.result["error"]
    assert gate.action(p.action_id)["state"] == "failed"
    working = FakeExecutor()
    again = gate.execute(action, working, at(3))
    assert (again.status, again.code, again.executed) == ("already_done", "failed", False)
    assert working.count() == 0
    assert event_types(gate.conn, p.action_id)[-2:] == ["execution.failed", "execution.blocked"]


@pytest.mark.inv("INV-9")
def test_a_result_that_cannot_be_stored_is_still_recorded_as_one_execution(gate):
    class Odd(FakeExecutor):
        def execute(self, a):
            super().execute(a)
            return {"when": object()}

    action = scenario_action(ALLOWED)
    gate.propose(action, at(1))
    tool = Odd()
    assert gate.execute(action, tool, at(2)).result == {"unstorable_result": "dict"}
    assert gate.execute(action, tool, at(3)).status == "already_done" and tool.count() == 1


# -- INV-10 -------------------------------------------------------------------------------


@pytest.mark.inv("INV-10")
@pytest.mark.parametrize("scenario", [ALLOWED, HELD])
def test_a_completed_action_cannot_be_replayed(gate, fake, scenario):
    action = scenario_action(scenario)
    p = gate.propose(action, at(1))
    if p.request_id:
        assert gate.approve(p.request_id, DANA, at(2)).ok
    first = gate.execute(action, fake, at(3))
    assert first.status == "executed"
    for minute in range(4, 8):
        r = gate.execute(action, fake, at(minute))
        assert (r.status, r.executed, r.result) == ("already_done", False, first.result)
    re = gate.propose(action, at(9))  # proposing it again does not reopen it
    assert re.repeated and re.state == "succeeded"
    assert gate.execute(action, fake, at(10)).status == "already_done"
    assert fake.count() == 1
    assert gate.conn.execute("SELECT COUNT(*) FROM events WHERE type = 'execution.started'").fetchone()[0] == 1


@pytest.mark.inv("INV-10")
def test_a_key_reused_for_a_different_action_is_denied_and_runs_nothing(gate, fake):
    action = scenario_action(ALLOWED)
    gate.propose(action, at(1))
    assert gate.execute(action, fake, at(2)).status == "executed"
    other = scenario_action("g4-book", idempotency_key=action["idempotency_key"])
    p = gate.propose(other, at(3))
    assert (p.decision.outcome, p.decision.rule_id) == ("deny", "GH-KEY-REUSE")
    assert gate.execute(other, fake, at(4)).code == "payload_changed"
    assert fake.count() == 1


@pytest.mark.inv("INV-10")
@pytest.mark.parametrize("scenario", [ALLOWED, HELD])
def test_concurrent_attempts_with_the_same_key_yield_one_execution(db, scenario):
    action = prepared(db, scenario)
    workers = 8
    start = threading.Barrier(workers)
    in_tool = threading.Event()

    class Slow(FakeExecutor):
        def execute(self, a):
            in_tool.wait(0.2)  # hold the tool call open so the other attempts arrive while it is in flight
            return super().execute(a)

    tool = Slow()
    results, errors = [], []

    def attempt() -> None:
        conn = connect(db)
        try:
            start.wait(timeout=10)
            results.append(Gatehouse(conn).execute(action, tool, at(3)))
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    assert tool.count(action["idempotency_key"]) == 1
    statuses = sorted(r.status for r in results)
    assert statuses.count("executed") == 1
    assert set(statuses) <= {"executed", "in_flight", "already_done"} and len(statuses) == workers
    assert sum(r.executed for r in results) == 1
    conn = connect(db)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'execution.started'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 1
    assert replay(conn).ok
    conn.close()


@pytest.mark.inv("INV-10")
def test_concurrent_proposals_with_the_same_key_yield_one_action(db):
    action = scenario_action("g4-book")
    workers = 8
    start = threading.Barrier(workers)
    results, errors = [], []

    def attempt() -> None:
        conn = connect(db)
        try:
            start.wait(timeout=10)
            results.append(Gatehouse(conn).propose(dict(action), at(1)))
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    assert len({r.action_id for r in results}) == 1
    assert sorted(r.repeated for r in results) == [False] + [True] * (workers - 1)
    conn = connect(db)
    assert conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'decision.recorded'").fetchone()[0] == 1
    conn.close()
