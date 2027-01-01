"""P1-7: the CLI walk-through in the README works as written."""

from __future__ import annotations

import json
import re

import pytest

from gatehouse.cli import main

T = "2026-12-24T22:{:02d}:00-06:00"


@pytest.fixture
def run(tmp_path, capsys):
    db = str(tmp_path / "demo.sqlite")

    def _run(minute: int, *argv: str) -> tuple[int, str]:
        code = main(["--db", db, "--now", T.format(minute), *argv])
        return code, capsys.readouterr().out

    return _run


@pytest.mark.inv("INV-8")
def test_readme_walkthrough_one_held_action_approved_and_executed(run):
    code, out = run(0, "init")
    assert code == 0 and "policy demo-1 loaded" in out

    code, out = run(1, "propose", "--scenario", "refund-large")
    assert code == 0 and "decision  HOLD  rule R-REFUND-LARGE" in out
    request = re.search(r"request\s+(req-[0-9a-f]+)", out).group(1)

    code, out = run(2, "queue")
    assert request in out and "billing.issue_refund" in out and '"amount_usd": 250' in out

    code, out = run(3, "execute", "--scenario", "refund-large")
    assert code == 2 and "awaiting_approval" in out and "tool called this time: no" in out

    code, out = run(4, "approve", request, "--as", "g4-intake-desk")
    assert code == 2 and "self_approval" in out

    code, out = run(5, "approve", request, "--as", "dana.okafor@example.com")
    assert code == 0 and out.startswith("approved")

    code, out = run(6, "execute", "--scenario", "refund-large")
    assert code == 0 and out.startswith("executed") and "tool called this time: yes" in out and '"id": "refund-1"' in out

    code, out = run(7, "execute", "--scenario", "refund-large")
    assert code == 0 and out.startswith("already_done") and "tool called this time: no" in out

    code, out = run(8, "log")
    types = [line.split()[2] for line in out.strip().splitlines()]
    assert types == ["policy.loaded", "action.proposed", "decision.recorded", "hold.created", "execution.refused",
                     "approval.refused", "approval.granted", "execution.started", "execution.succeeded", "execution.blocked"]

    code, out = run(9, "replay")
    assert code == 0 and "OK" in out and "events 10  decisions rebuilt 1" in out


@pytest.mark.inv("INV-12")
def test_cli_replay_exits_non_zero_and_names_the_tampered_row(run, tmp_path):
    import sqlite3

    run(0, "init")
    run(1, "propose", "--scenario", "g2-send-email")
    code, out = run(2, "head")
    head = out.split()[1]
    assert run(3, "replay", "--expect-head", head)[0] == 0

    conn = sqlite3.connect(tmp_path / "demo.sqlite")
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET body = replace(body, '\"deny\"', '\"allow\"') WHERE seq = 3")
    conn.commit()
    conn.close()

    code, out = run(4, "replay")
    assert code == 1 and "FAILED" in out and "event 3: hash_mismatch" in out
    code, out = run(5, "replay", "--json")
    report = json.loads(out)
    assert code == 1 and report["ok"] is False and {"seq": 3, "kind": "hash_mismatch"}.items() <= report["problems"][0].items()


@pytest.mark.inv("INV-1")
def test_cli_denies_bad_input_without_crashing(run, tmp_path):
    code, out = run(0, "propose", "--scenario", "g2-read-contact")  # before any policy is loaded
    assert code == 0 and "DENY  rule GH-NO-POLICY" in out
    run(1, "init")
    code, out = run(2, "propose", "--json", "{nope")
    assert code == 0 and "DENY  rule GH-UNPARSEABLE" in out
    bad = tmp_path / "action.json"
    bad.write_text('{"agent": "g2-lead-triage-crew"}', encoding="utf-8")
    code, out = run(3, "propose", "--file", str(bad))
    assert code == 0 and "DENY  rule GH-MALFORMED" in out
    code, out = run(4, "scenarios")
    assert code == 0 and "refund-large" in out
    assert run(5, "expire") == (0, "expired 0 request(s)\n")
    assert run(6, "replay")[0] == 0


@pytest.mark.inv("INV-4")
def test_cli_expire_and_deny(run):
    run(0, "init")
    _, out = run(1, "propose", "--scenario", "refund-large")
    refund = re.search(r"request\s+(req-[0-9a-f]+)", out).group(1)
    _, out = run(2, "propose", "--scenario", "g4-book-after-hours")
    booking = re.search(r"request\s+(req-[0-9a-f]+)", out).group(1)
    code, out = run(3, "deny", booking, "--as", "luis.ferreira@example.com", "--note", "Call them in the morning.")
    assert code == 0 and out.startswith("denied")
    code, out = run(30, "expire")
    assert code == 0 and out == f"expired 1 request(s): {refund}\n"
    code, out = run(31, "approve", refund, "--as", "dana.okafor@example.com")
    assert code == 2 and "not_pending" in out
    assert "no requests are waiting" in run(32, "queue")[1]
    assert run(33, "replay")[0] == 0
