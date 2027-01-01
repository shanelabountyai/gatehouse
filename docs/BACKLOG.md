# Backlog — Gatehouse

Each card ends with a passing test and a commit. Acceptance criteria are the PRD's (`docs/prd.md` §Acceptance criteria).

Status: `todo` · `doing` · `done` · `blocked`.

## Phase 0 — scaffold

| # | Card | Done when | Status |
|---|---|---|---|
| K0 | Empty repo: one README commit on `main`; everything else on `kickoff`. | `main` has exactly one commit. | done |
| K1 | `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, package stub. | `uv sync --frozen` succeeds (P0-1). | done |
| K2 | CI workflow: `uv sync --frozen`, `uv run pytest`, on push and pull_request, `permissions: contents: read`. | Workflow file committed; first run observed on the pushed branch (P0-3). | done |
| K3 | An empty passing test run. | `uv run pytest` passes (P0-2). | done |

## Phase 1 — the pure engine

| # | Card | Done when | Status |
|---|---|---|---|
| E1 | PRD with domain model, invariants INV-1 to INV-14, phases, acceptance, Decisions for Shane. | `docs/prd.md` committed. | done |
| E2 | Kit: `CLAUDE.md`, `KICKOFF.md`, `docs/DECISIONS.md`, this file, `NEXT.md`. | Committed. | done |
| E3 | Policy model: actions, effect tiers, rules as versioned data, fail-closed evaluation. | `tests/test_policy.py` passes (P1-1; INV-1, 2, 3). | done |
| E4 | Approval queue: hold, expiry, named approver, binding to action hash and policy digest, single-use. | `tests/test_approvals.py` passes (P1-2; INV-4 to 8). | done |
| E5 | Idempotent execution: start before, result after, crash points, concurrency, reconcile. | `tests/test_execution.py` passes (P1-3; INV-9, 10). | done |
| E6 | Audit log: append-only hash chain; state and event in one transaction. | `tests/test_audit.py` passes (P1-4; INV-11). | done |
| E7 | Replay: rebuild every decision from the log, verify the chain, name tampering. | `tests/test_audit.py` passes (P1-4; INV-12). | done |
| E8 | Fake executor; demo policy; synthetic scenarios modelled on G2 and G4. | `tests/test_scenarios.py` passes (P1-5; INV-14). | done |
| E9 | `now` as an argument everywhere; no wall clock in the engine. | `tests/test_clock.py` passes (P1-6; INV-13). | done |
| E10 | CLI: init, propose, queue, approve, deny, execute, expire, reconcile, log, head, replay. | `tests/test_cli.py` passes. | done |
| E11 | One test or more per invariant, checked by a test. | `tests/test_invariant_coverage.py` passes (P1-6). | done |
| E12 | README for a reviewer with the CLI walk-through and the scope-honesty block. | `README.md` committed; the walk-through is what `tests/test_cli.py` runs (P1-7). | done |
| E13 | `tools/mutation_check.py`: weaken one check at a time, confirm a test fails. | Every listed mutation is KILLED. | done |
| E14 | `docs/PHASE2_PLAN.md`, `NEXT.md`, push `kickoff`, one draft PR, not merged. | Draft PR open. | done |

## Phase 2 — adapters and operator view (gate: Shane's answers in `docs/PHASE2_PLAN.md`)

| # | Card | Done when | Status |
|---|---|---|---|
| A0 | Shane answers the Phase 2 questions; decisions recorded. | Rows in `docs/DECISIONS.md`. | todo (owner) |
| A1 | Policy for G2 from its real rules (`safety.py`, `hubspot.py`): reads allowed, notes on synthetic contacts only, no sends, no deal edits. | Policy file plus scenario tests. | todo |
| A2 | G2 adapter: a `HubSpotClient` that proposes and executes through Gatehouse around G2's own client. On a branch of `g2-lead-triage-crew`, with the owner's go. | G2's existing tests pass unchanged; a note write shows in the Gatehouse log (P2-1). | todo |
| A3 | Policy for G4 from its real rules (`desk.py`, `safety.py`): bookings, follow-ups, confirmations, owner alerts. | Policy file plus scenario tests. | todo |
| A4 | G4 adapter around `Store.book_first_free` and `Store.log_outbound`. On a branch of `g4-intake-desk`, with the owner's go. | G4's existing tests pass unchanged (P2-1). | todo |
| A5 | Consent comes from G0's `audience.consent`, called by the adapter, not from a flag the agent sets. G0's contracts unchanged. | Test with a G0 stub (P2-3). | todo |
| A6 | Idempotency keys derived from each agent's own ids (lead id and note kind; intake id and outbound kind). | A re-run of the same lead or intake executes nothing twice. | todo |
| A7 | Operator view: the queue, approve and deny, the log, replay. Form decided in A0. | A held action from each agent is approved there and runs once (P2-2). | todo |
| A8 | Per-tool reconcile: which tools can answer "did this key run?". | Table in the docs; test per tool. | todo |

## Phase 3 — identity, notification, anchoring

| # | Card | Status |
|---|---|---|
| I1 | Signed agent identity and approver identity, instead of caller-supplied strings. | todo |
| I2 | Notify approvers of a new hold; remind before expiry. | todo |
| I3 | Anchor the log head outside the database on a schedule; `replay` checks the anchor. | todo |
| I4 | Rate limits and budgets per agent as policy conditions. | todo |

## Phase 4 — policy authoring

| # | Card | Status |
|---|---|---|
| P1 | Dry-run a new policy against the recorded log and show which past decisions would change. | todo |
| P2 | Approver groups per rule; two different approvers for `irreversible`. | todo |
| P3 | Payload schemas per action in the catalogue, so a missing field is caught before rule evaluation. | todo |
