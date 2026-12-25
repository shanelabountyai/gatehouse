# NEXT

State (2026-12-24, end of the unattended kickoff run): **PRD, kickoff kit, Phase 0 and Phase 1 are built on branch `kickoff`**, one draft pull request against `main`, not merged. **Stopped at the Phase 2 gate.** Nothing is deployed. No live model call was made and none exists in the code. G2, G4 and G0 were read and not touched.

## Gate

Run in the run's container (uv 0.11.32, CPython 3.12.3, pytest 9.2.0), from a deleted `.venv`:

- `uv sync --frozen` — exit 0.
- `uv run pytest` — **186 passed, 0 failed, 0 skipped**.
- `uv run python tests/test_invariant_coverage.py` — 14 of 14 invariants have at least one marked test.
- `uv run python tools/mutation_check.py` — 21 hand-picked weakenings of the gate, 21 caught by a test, 0 survived.
- CI on the pushed branch: success, 186 passed (details under "CI" below).

## Built

- `docs/prd.md`: who it is for, the problem, in and out, the domain model, INV-1 to INV-14, phases 0 to 4, acceptance criteria, ten Decisions for Shane (S-1 to S-10).
- Kit: `CLAUDE.md`, `KICKOFF.md`, `docs/BACKLOG.md`, `docs/DECISIONS.md` (D-1 to D-26), `docs/PHASE2_PLAN.md`, this file.
- Phase 0: `pyproject.toml` (no runtime dependencies), `uv.lock`, `.python-version`, `.gitignore`, `.github/workflows/ci.yml`.
- Phase 1, `src/gatehouse/`: policy model (`model.py`, `policy.py`), approval queue and idempotent execution (`engine.py`), hash-chained log (`audit.py`, `store.py`), `replay.py`, fake executor (`executors.py`), demo policy with 17 rules and 23 synthetic scenarios (`fixtures/`), CLI (`cli.py`).
- The one end-to-end journey: a held refund is proposed, cannot run, cannot be approved by the agent that asked, is approved by a named human, runs once on the fake, cannot be run again, and `replay` verifies it. `tests/test_cli.py` runs it through the CLI.

## Stubbed, deferred or not verified (said plainly)

- **The only executor is a fake.** It records calls in memory or a local JSON file. No real tool has been called through Gatehouse.
- **No adapters.** G2 and G4 do not use Gatehouse. The scenarios are modelled on their code, read at `7e7cbed` and `70af131`.
- **Identity is not authenticated.** Agent ids and approver names are strings from the caller.
- **At most once, not exactly once.** An action interrupted between the tool call and the recorded result is left for a named human to reconcile; it is never run again automatically (D-15).
- **Crash tests simulate a crash** with a hook that raises, then a new connection to the same file. No process was killed and no power cut was simulated.
- **Concurrency was tested with eight threads on one SQLite file**, on one machine. Nothing is claimed beyond that.
- **A cut-off log tail is not visible in the hash chain alone**; replay compares the tables and accepts `--expect-head`. No outside anchor exists yet (D-19).
- **The refund action, its dollar thresholds, the two-recipient follow-up and the hold lifetimes are invented placeholders**, labelled in the fixture file.
- **The CLI was run by hand once and by `tests/test_cli.py`.** It was not tried on macOS or Windows.
- **`add_repo` was not available to the run**; the repo was already attached with push access (D-4).
- **No licence was chosen** (D-25).

## You:

1. **You:** read the draft pull request, top to bottom once. Do not merge yet.
2. **You:** answer the ten Decisions for Shane in `docs/prd.md` (S-1 to S-10). The three that change the most code if you disagree: S-1 (which rule wins), S-3 (who finishes an interrupted action), S-6 (what a policy change does to waiting work).
3. **You:** answer Q1 to Q7 in `docs/PHASE2_PLAN.md`. Q5 is the gate: may a run open draft PRs on `g2-lead-triage-crew` and `g4-intake-desk`?
4. **You:** run it once on your Mac: `git fetch && git checkout kickoff && uv sync --frozen && uv run pytest`, then the README walk-through.
5. **You:** pick a licence or say none (S-10).
6. **You:** when satisfied, mark the PR ready and merge it yourself. The run will not.

## Next items

- Phase 2 cards A0 to A8 in `docs/BACKLOG.md`, after your answers.
- Small engine work Phase 2 needs first, listed in `docs/PHASE2_PLAN.md` §What the engine needs before adapters.

## CI

GitHub Actions `ci` on commit `74a96b2` (the commit before this file was last edited), checked through the REST API: push run 51724674500 **success**, pull_request run 51724768150 **success**; the job log shows CPython 3.12.16 and `186 passed`. The commit that records this line triggers one more run; its result is on the pull request's checks.
