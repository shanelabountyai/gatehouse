"""P1-5: the fake executor and the synthetic scenarios. INV-14 synthetic only, no outside calls."""

from __future__ import annotations

import ast
import copy
import json
import re
from pathlib import Path

import pytest

from gatehouse import fixtures
from gatehouse.replay import replay

from .conftest import DANA, at

SRC = Path(__file__).resolve().parents[1] / "src" / "gatehouse"
FORBIDDEN_IMPORTS = {"anthropic", "openai", "httpx", "requests", "urllib", "http", "socket", "aiohttp", "hubspot",
                     "smtplib", "ssl", "ftplib", "subprocess", "boto3", "google", "mcp"}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+)")


@pytest.mark.inv("INV-14")
@pytest.mark.parametrize("s", fixtures.scenarios(), ids=lambda s: s["name"])
def test_scenario_gets_the_expected_decision(gate, s):
    p = gate.propose(copy.deepcopy(s["action"]), at(1))
    assert (p.decision.outcome, p.decision.rule_id) == (s["expect"]["outcome"], s["expect"]["rule_id"])


@pytest.mark.inv("INV-14")
def test_all_scenarios_run_end_to_end_on_the_fake_and_replay_clean(gate, fake):
    ran, tick = 0, 0
    for s in fixtures.scenarios():
        action = copy.deepcopy(s["action"])
        tick += 3
        p = gate.propose(action, at(seconds=tick))
        if p.decision.outcome == "hold":
            assert gate.approve(p.request_id, DANA, at(seconds=tick + 1)).ok
        r = gate.execute(action, fake, at(seconds=tick + 2))
        if p.decision.outcome == "deny":
            assert (r.status, r.executed) == ("refused", False)
        else:
            assert (r.status, r.executed) == ("executed", True) and r.result["fake"] is True
            ran += 1
    assert fake.count() == ran > 0
    report = replay(gate.conn)
    assert report.ok, [str(p) for p in report.problems]
    assert report.decisions_checked == len(fixtures.scenarios())


@pytest.mark.inv("INV-14")
def test_every_address_in_the_fixtures_is_on_a_reserved_example_domain():
    text = json.dumps(fixtures.scenarios()) + json.dumps(fixtures.demo_policy())
    domains = {d.lower() for d in EMAIL.findall(text)}
    assert domains and domains <= {"example.com", "example.net", "example.org"}


@pytest.mark.inv("INV-14")
def test_scenarios_cover_all_three_outcomes_both_agents_and_every_tier():
    S = fixtures.scenarios()
    assert {s["expect"]["outcome"] for s in S} == {"allow", "hold", "deny"}
    assert {"g2-lead-triage-crew", "g4-intake-desk"} <= {s["action"]["agent"] for s in S}
    assert {s["action"]["effect"] for s in S} == {"read", "reversible_write", "reaches_people", "irreversible"}
    assert len({s["name"] for s in S}) == len(S) == len({s["action"]["idempotency_key"] for s in S})


@pytest.mark.inv("INV-14")
def test_the_package_imports_no_network_or_provider_library():
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN_IMPORTS, f"{path.name} imports {name}"


@pytest.mark.inv("INV-14")
def test_the_project_declares_no_runtime_dependency():
    import tomllib
    project = tomllib.loads((SRC.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dependencies"] == []
    assert "optional-dependencies" not in project
