# Gatehouse

Agent control plane: a policy gate between AI agents and the tools they call. Spec: `docs/prd.md`. Start: `KICKOFF.md`. Status: `NEXT.md`. Decisions: `docs/DECISIONS.md`. Cards: `docs/BACKLOG.md`.

Rules for any Claude Code session here:

**Honesty**
- Synthetic data only. Every person and company is invented and on `example.com`. No real contact data anywhere.
- No invented numbers, statistics, benchmarks, customers or testimonials, in code, docs, README, PRD or PR text. A count you report must come from a command you ran.
- Never call Gatehouse live, launched or in production. It is not deployed.
- Report what could not run, and what was not verified, in `NEXT.md` and the PR body.

**Safety of the gate**
- Fail closed. When the spec is unclear, take the reading that blocks or holds, record it in `docs/DECISIONS.md`, and list it under "Decisions for Shane" in `docs/prd.md`.
- Every invariant in `docs/prd.md` (INV-n) keeps at least one test marked `@pytest.mark.inv("INV-n")`. Never delete, skip or weaken a test to get green.
- The engine never reads the wall clock: `now` is an argument. Only `src/gatehouse/cli.py` may call `datetime.now`.
- No live model calls, no API keys, no provider SDKs, no network libraries in the package. No call to HubSpot or any real system.
- Do not change G0's contracts. Do not touch G2, G4 or G0 without the owner's explicit go.

**Working rules**
- Python 3.12, uv, committed `uv.lock`. Gate: `uv sync --frozen` then `uv run pytest`.
- One working branch per run; never commit to or push `main`; never force-push; never merge; draft PRs only.
- No deploys, no hosting or account changes, no environment variables or secrets.
- Small commits that name their files; never `git add -A`.
- Keep `NEXT.md` and `docs/DECISIONS.md` current.
