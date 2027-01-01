"""P1-6: every invariant named in the PRD has at least one test that carries its id."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def prd_invariants() -> list[str]:
    text = (ROOT / "docs" / "prd.md").read_text(encoding="utf-8")
    return re.findall(r"^- \*\*(INV-\d+) ", text, flags=re.MULTILINE)


def marked_invariants() -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in (ROOT / "tests").glob("test_*.py"):
        for inv in re.findall(r'@pytest\.mark\.inv\("(INV-\d+)"\)', path.read_text(encoding="utf-8")):
            counts[inv] = counts.get(inv, 0) + 1
    return counts


def test_the_prd_names_its_invariants_in_order_without_gaps():
    ids = prd_invariants()
    assert ids and ids == [f"INV-{i}" for i in range(1, len(ids) + 1)]


def test_every_invariant_has_at_least_one_test():
    tested = marked_invariants()
    missing = [inv for inv in prd_invariants() if tested.get(inv, 0) < 1]
    assert missing == []


def test_no_test_names_an_invariant_the_prd_does_not_have():
    assert set(marked_invariants()) <= set(prd_invariants())


if __name__ == "__main__":  # `uv run python tests/test_invariant_coverage.py` prints the table
    tested = marked_invariants()
    for inv in prd_invariants():
        print(f"{inv:<7} {tested.get(inv, 0)} marked test function(s)")
    print(f"{sum(1 for i in prd_invariants() if tested.get(i))} of {len(prd_invariants())} invariants covered")
