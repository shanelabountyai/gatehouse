# Kickoff — Gatehouse

Started 2026-12-24 by an unattended cloud run on branch `kickoff`. The run wrote the PRD, the kickoff kit, Phase 0 (scaffold) and Phase 1 (the pure engine), and stopped at the Phase 2 gate with one draft pull request. What it did and did not do is in `NEXT.md`; why, in `docs/DECISIONS.md`.

The block below is the prompt of that scheduled run, as the run received it. Keep this file in sync with any later run.

```
Nobody is watching this run: do not ask questions. Take the most reasonable reading and record each judgment call as the next numbered row in docs/DECISIONS.md (the file does not exist yet: you create it, starting at D-1) and in the PR body.

CONNECTORS: never call Notion, Stripe or Postman, even if attached. Call no connector at all except Claude_Code_Remote (add_repo). No HubSpot, Gmail, Drive, Vercel, Zapier, Gamma or Indeed calls. GitHub via git and gh CLI (REST; GraphQL may be blocked; open the PR with `gh api repos/shanelabountyai/gatehouse/pulls ... -F draft=true`) is the only outside service.

JOB: start a new build-log project for Shane LaBounty (Lab Intelligence), repo shanelabountyai/gatehouse: write the PRD, the kickoff kit, Phase 0 (scaffold) and the Phase 1 build, then stop at the Phase 2 gate with ONE draft PR.

WHAT GATEHOUSE IS: an agent control plane. A policy gate that sits between AI agents and the tools they call. It decides, for each proposed tool action, allow, hold for a human, or deny; runs a hold-for-human approval queue; makes execution idempotent; and keeps an audit trail that can be replayed and verified. It is a portfolio piece for senior AI-transformation roles: the story is "agents are easy; governing what an agent is allowed to do is the hard part". Its first consumers, in a LATER phase, are two of Shane's existing agent projects: G2 Lead Triage Crew (shanelabountyai/g2-lead-triage-crew) and G4 Intake Desk (shanelabountyai/g4-intake-desk). It is separate from the G0 shared capability layer (shanelabountyai/g0-shared-layer) and must not change G0's contracts.

REPO SETUP: add_repo owner shanelabountyai repo gatehouse with access "push", then clone with a 10-minute timeout. Then read, READ-ONLY, by plain `git clone --depth 1` of the public repos (never add_repo them with push, never push, branch, comment or open PRs there): g0-shared-layer (CLAUDE.md, NEXT.md, README.md, docs/prd.md, docs/DECISIONS.md, pyproject.toml, .github/workflows/ci.yml, contracts/), g2-lead-triage-crew (CLAUDE.md, NEXT.md, docs/prd.md, src/triage/hubspot.py, src/triage/crew.py) and g4-intake-desk (CLAUDE.md, NEXT.md, docs/prd.md, src/intake_desk/). Use them for conventions and to learn which real tool actions those agents take. One repo at a time; at most 2 git network operations per repo at once.

PREFLIGHT FACTS (Dec 24 2026, 10:05 PM CT): shanelabountyai/gatehouse exists, is public and is EMPTY: no commits, no branches, no PRs. Reference commits at preflight: g0-shared-layer main 6f5e605, g2-lead-triage-crew main 7e7cbed, g4-intake-desk main 70af131. Checked in g0-shared-layer at that commit: it has no approval gate, no permission tiers and no action idempotency (its NEXT.md lists "a claims.registry write path behind an owner approval" only as a v1.1 candidate), so gatehouse does not duplicate it. If gatehouse is missing at run time, or is NOT empty (any branch or commit exists): change nothing, send the notification saying exactly what you found, stop.

EMPTY-REPO RULE: because there is no main, create it with exactly ONE commit containing only README.md (the project name and one line: "Kickoff in progress; see the open pull request.") and push it. That is the only push to main, ever. Everything else goes on branch `kickoff`, cut from that commit.

STACK (decided, record as D-1): Python 3.12, uv with a committed uv.lock, pytest, SQLite (one file; `:memory:` in tests), a library plus a CLI. Mirror the g0-shared-layer layout and conventions: CLAUDE.md, KICKOFF.md, NEXT.md, README.md, docs/prd.md, docs/DECISIONS.md, docs/BACKLOG.md, src/, tests/, and .github/workflows/ci.yml running `uv sync --frozen` then `uv run pytest` on push and pull_request with `permissions: contents: read`. No web UI in Phase 1. No live model calls, no API key, no provider SDK anywhere in Phase 1: the gate is deterministic code.

SCOPE, in order:
1. docs/prd.md: who it is for, the problem, what is in and out, the domain model, the named invariants (INV-1...), phases (Phase 1 pure engine; Phase 2 adapters for G2 and G4 plus an operator view; later phases as you see fit), acceptance criteria per phase, and a "Decisions for Shane" section: each open product question one at a time, with options, a recommendation, and the default you built on.
2. CLAUDE.md (project rules incl. honesty rules: synthetic data only; no invented numbers, statistics, benchmarks, customers or testimonials; never call it live, launched or in production; report what could not run), KICKOFF.md, docs/BACKLOG.md (cards for every phase), docs/DECISIONS.md, NEXT.md.
3. Phase 0: scaffold, pyproject, lockfile, CI workflow, an empty passing test run.
4. Phase 1 build, the pure engine. Minimum content; the PRD may add to it but not drop any of it:
   a. Policy model. Actions carry agent identity, tool, action name, payload and declared effect tier (read; reversible write; reaches other people; irreversible). Rules are data, versioned, matched on agent, tool, action and conditions such as an amount threshold or recipient count. A decision is allow, hold or deny with the rule id and a plain reason. Fail closed: an unknown tool, unknown action, unparseable payload or missing rule is deny, never allow.
   b. Approval queue. A hold creates a request with an expiry. A named human approves or denies. An approval is bound to a hash of the exact action payload and policy version: any change to the payload needs a new approval. An expired request is denied. The requesting agent identity can never approve its own request. An approval is single-use.
   c. Idempotent execution. Each action has an idempotency key. The engine records intent before executing and the result after; a retry after a crash at any point never executes twice; an approved and executed action cannot be replayed; two concurrent attempts with the same key yield one execution.
   d. Audit trail. Append-only, hash-chained event log covering proposal, decision, hold, approval or denial, expiry, execution start and result. A `replay` command rebuilds every decision from the log and verifies the chain; tampering with any row is detected and named.
   e. A fake tool executor and synthetic scenario fixtures modelled on the real actions you read in G2 (for example a CRM note write) and G4, with invented people and companies on example.com. No call to HubSpot or any real system.
   f. Tests: one or more tests per named invariant, including crash-point tests for (c), expiry and payload-change tests for (b), fail-closed tests for (a), tamper tests for (d). Take `now` as an argument everywhere; no wall clock inside the engine.
   g. README for a reviewer: what it is, how to run the tests and a short CLI walk-through of one held action being approved and executed, and a scope-honesty block (not deployed; synthetic data; no live model; adapters for G2/G4 not built yet).
5. STOP at the Phase 2 gate. Do not build adapters, do not touch G2, G4 or G0, do not build a UI. Write docs/PHASE2_PLAN.md with the plan and the questions that need Shane.
When the spec is ambiguous: pick the safer reading (the one that blocks or holds an action rather than allows it), record it as a decision row, and list it under "Decisions for Shane". Do not guess silently.

HARD RULES: one working branch `kickoff`. Apart from the single README commit described above, never commit to or push main. Never force-push. Never merge, never mark the PR ready. No deploys, no hosting or account changes, no environment variables or secrets, no secrets in commits. No live external writes of any kind. Never delete, skip or weaken a test to get green. No invented numbers, statistics, benchmarks or testimonials anywhere, including the README and PRD; counts you report must come from a command you ran. Small commits naming their files; never `git add -A`.

GATE: `uv sync --frozen` then `uv run pytest`. Record the exact commands and results (passed, failed, skipped counts). If uv or a dependency cannot be installed in this environment, say which step failed and the exact error, and let CI on the pushed branch be the gate: check the CI run's result through the REST API and report it.

HAND-OFF: update NEXT.md (state, what was built, what is stubbed or deferred said plainly, the owner's hand steps as "You:" lines, next items). Push with `git push -u origin kickoff`. Open ONE draft pull request from `kickoff` to main titled "gatehouse: PRD, kickoff kit and Phase 1 engine", not merged. PR body: an "At a glance" block (who it is for, what was decided and left out, the one end-to-end journey that works, what is next), what was built, each Phase 1 acceptance item with its evidence, every decision row added, anything not verified, the exact gate results, the "Decisions for Shane" list, and the owner's hand steps. Claim nothing that was not verified.

FINAL OUTPUT: a PushNotification in <routine_summary> tags, under 300 characters: the PR link, the gate status in one line (tests passed/failed/skipped, CI result), the number of invariants covered, the number of decisions waiting for Shane, and the one thing he should do next. If you stopped early, say why first.
```

## Starting the next run (Phase 2)

Do not start it from this prompt. Phase 2 needs the answers in `docs/PHASE2_PLAN.md` first; write a new prompt from that file and put it here.
