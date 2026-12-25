# gatehouse

**Agents are easy; governing what an agent is allowed to do is the hard part.** Gatehouse is a policy gate that sits between an AI agent and the tools it calls. For each proposed tool action it answers **allow**, **hold for a human**, or **deny**; it runs the approval queue for held actions; it makes execution idempotent; and it keeps an audit trail that can be replayed and verified.

This README is written for someone deciding whether the engineering is sound. The spec is `docs/prd.md`; every decision is numbered in `docs/DECISIONS.md`; current state and the owner's hand steps are in `NEXT.md`.

> **Scope, said plainly**
> - **Not deployed.** This is a library and a command-line tool that run on your machine. Nothing is hosted.
> - **Synthetic data only.** Every person and business in the fixtures is invented, on `example.com`.
> - **No live model.** The gate is deterministic code: no model call, no API key, no provider SDK.
> - **No real tools.** The only executor is a fake that records calls in memory or a local JSON file. Nothing calls HubSpot or any other system.
> - **Adapters for G2 and G4 are not built yet.** The scenarios are modelled on what those two agents do; the agents themselves are untouched. That is Phase 2 (`docs/PHASE2_PLAN.md`).
> - **Names are not authenticated.** The agent id and the approver name are strings the caller supplies. The engine enforces the rules about them; proving who is calling is Phase 3.

## What it does

| The question | The answer Gatehouse gives | Where |
|---|---|---|
| May this agent take this action? | `allow`, `hold` or `deny`, with the rule id and a plain reason. Anything unknown, unreadable or uncovered is `deny`. | `policy.py` |
| A human has to say yes. Who, and until when? | A request in a queue with an expiry. Only a human named in the policy can decide it; the agent that asked never can. An expired request is a denial. | `engine.py` |
| Is the approval for *this* action? | The approval is bound to a hash of the whole action and to the policy's content hash. Change the payload, or the policy, and it no longer applies. It is used once. | `engine.py` |
| The process died half-way. Did the action run? Will a retry run it twice? | The start is recorded before the tool is called and the result after. A retry never calls the tool a second time. | `engine.py` |
| What happened, and can you prove it? | An append-only, hash-chained log. `gatehouse replay` rebuilds every decision from the log alone and names any row that was changed. | `audit.py`, `replay.py` |

## Run the tests

```
uv sync --frozen
uv run pytest
```

Python 3.12, no runtime dependencies (standard library only), `pytest` for tests. CI (`.github/workflows/ci.yml`) runs the same two commands on push and pull request.

Two more commands that print evidence rather than pass or fail:

```
uv run python tests/test_invariant_coverage.py   # each PRD invariant and how many tests carry its id
uv run python tools/mutation_check.py            # weakens one safety check at a time; every line should say KILLED
```

## Walk-through: one held action, approved and executed

A refund is used because it is irreversible and has an amount threshold. It is an invented action: neither G2 nor G4 issues refunds. `--now` is given so the output below is reproducible; leave it out and the CLI uses the system clock (the CLI is the only place that reads it).

```
$ uv run gatehouse --now 2026-12-24T22:00:00-06:00 init
policy demo-1 loaded  digest be8d3b95910c  rules 17  approvers dana.okafor@example.com, luis.ferreira@example.com

$ uv run gatehouse --now 2026-12-24T22:01:00-06:00 propose --scenario refund-large
decision  HOLD  rule R-REFUND-LARGE  policy demo-1
reason    A refund over the small-refund threshold needs the owner (placeholder threshold).
action    act-2d04140fa36ef7f5  state held
request   req-2d04140fa36ef7f5  expires 2026-12-25T04:16:00.000000Z

$ uv run gatehouse queue
req-2d04140fa36ef7f5  g4-intake-desk  billing.issue_refund  (irreversible)  expires 2026-12-25T04:16:00.000000Z
    why held: A refund over the small-refund threshold needs the owner (placeholder threshold).  [R-REFUND-LARGE]
    payload:  {"amount_usd": 250, "contact_id": "c-4004", "why": "Repeat visit refunded"}
```

Running it before anyone approves is refused, and so is the agent approving itself:

```
$ uv run gatehouse --now 2026-12-24T22:02:00-06:00 execute --scenario refund-large
refused      awaiting_approval  tool called this time: no
             The action is held for a human and has not been approved.

$ uv run gatehouse --now 2026-12-24T22:03:00-06:00 approve req-2d04140fa36ef7f5 --as g4-intake-desk
refused   self_approval  The agent that asked cannot decide its own request.
```

A named human approves; the action runs once; running it again returns the recorded result without calling the tool:

```
$ uv run gatehouse --now 2026-12-24T22:04:00-06:00 approve req-2d04140fa36ef7f5 --as dana.okafor@example.com
approved  Request approved by dana.okafor@example.com.

$ uv run gatehouse --now 2026-12-24T22:05:00-06:00 execute --scenario refund-large
executed     succeeded  tool called this time: yes
             Executed once; result recorded.
result       {"action": "issue_refund", "call_number": 1, "fake": true, "id": "refund-1", "status": "done_in_fake_only", "tool": "billing"}

$ uv run gatehouse --now 2026-12-24T22:06:00-06:00 execute --scenario refund-large
already_done succeeded  tool called this time: no
             This action already ran; returning the recorded result. It was not executed again.
```

Then the record, and the proof:

```
$ uv run gatehouse log        # one line per event: policy.loaded, action.proposed, decision.recorded, hold.created, ...
$ uv run gatehouse replay
events 10  decisions rebuilt 1  not re-derivable 0  actions 1
head   10 <hash of the last event>
OK     the chain verifies and every decision rebuilt from the log matches what was recorded
```

`tests/test_cli.py` runs this walk-through and asserts each step. Other commands: `scenarios`, `deny`, `expire`, `reconcile`, `head`. The default database is `./gatehouse.sqlite`; the fake's record of calls is `./gatehouse.sqlite.fakeworld.json`. Both are git-ignored.

## The invariants

The PRD names fourteen. Each has tests marked with its id, and `tests/test_invariant_coverage.py` fails if one has none.

| | Invariant | Tests |
|---|---|---|
| INV-1 | Fail closed: no policy, unknown agent, tool or action, unreadable proposal, tier mismatch, unevaluable condition or no matching rule is `deny`. | `test_policy.py` |
| INV-2 | Every decision carries outcome, rule id, reason, policy version and digest, and is deterministic. | `test_policy.py` |
| INV-3 | The most restrictive matching rule wins; an irreversible action is never auto-allowed. | `test_policy.py` |
| INV-4 | A hold creates one request with an expiry; at or after expiry it is denied. | `test_approvals.py` |
| INV-5 | An approval is bound to the exact action and policy. | `test_approvals.py` |
| INV-6 | No self-approval; only a named human decides. | `test_approvals.py` |
| INV-7 | An approval is single-use. | `test_approvals.py` |
| INV-8 | Nothing runs without an allow or a valid approval. | `test_approvals.py`, `test_cli.py` |
| INV-9 | Start recorded before the tool call, result after; a crash at any point never causes a second execution. | `test_execution.py` |
| INV-10 | One idempotency key, at most one execution, also under concurrent attempts. | `test_execution.py` |
| INV-11 | The log is append-only and hash-chained; a state change and its event are one transaction. | `test_audit.py` |
| INV-12 | Replay rebuilds every decision from the log alone; tampering is detected and the row named. | `test_audit.py`, `test_cli.py` |
| INV-13 | No wall clock in the engine; `now` is an argument, timezone-aware, never backwards. | `test_clock.py` |
| INV-14 | Synthetic data only; the package imports no network or provider library. | `test_scenarios.py` |

## Things a reviewer should know before trusting it

- **At most once, not exactly once.** If the process dies after the tool was called and before the result was recorded, the engine cannot know whether the tool ran. It refuses to run the action again and leaves it for a named human to `reconcile`: the engine asks the tool whether that key ran, records the result if it did, abandons the action if it did not, and never calls the tool a second time. Exactly-once needs the tool to honour idempotency keys, which is a per-tool fact for Phase 2 (D-15).
- **The crash tests simulate a crash; they do not kill a process.** A hook raises at each of four points, the connection is closed, and a new connection retries against the same database file. A committed SQLite transaction surviving a real power cut is SQLite's guarantee, not something these tests prove.
- **The concurrency tests use eight threads with separate connections to one SQLite file.** That is the claim: one machine, one file. No claim is made about several machines or a network file system.
- **A cut-off tail of the log is not visible in the chain alone.** Replay also compares the working tables with the log, and `replay --expect-head <hash>` checks the head you saved earlier with `gatehouse head`. Keeping that hash somewhere outside the database is Phase 3 (D-19).
- **Someone who can rewrite the whole file can rewrite the whole chain.** Replay still catches a changed decision, because it evaluates each logged action again with the logged policy, and a step the log cannot justify (an execution with no approval, an approval by an agent). It cannot catch a history that is rewritten to be fully self-consistent. That is what the outside anchor is for.
- **The demo policy's numbers are placeholders**: the refund thresholds and the hold lifetimes are there to exercise the rules, not recommendations.

## How a policy looks

Rules are data (`src/gatehouse/fixtures/policy_v1.json`). A policy names its agents, its approvers, the tool catalogue with each action's effect tier (`read`, `reversible_write`, `reaches_people`, `irreversible`), and the rules:

```json
{"id": "R-G4-FOLLOW-UP-MANY", "agent": "g4-intake-desk", "tool": "outbox", "action": "send_follow_up",
 "when": [{"field": "recipients", "op": "count_gt", "value": 1}],
 "decision": "hold", "reason": "A message to more than one person needs a human."}
```

Conditions compare payload fields: `eq`, `ne`, `lt`, `lte`, `gt`, `gte`, `in`, `not_in`, `starts_with`, `ends_with` (and their `not_` forms), `count_eq`, `count_lt`, `count_lte`, `count_gt`, `count_gte`. A changed policy needs a new `version`; loading one voids anything decided under the old policy that has not run yet.

## Layout

```
src/gatehouse/
  model.py       actions, decisions, effect tiers, parsing (bad input is a deny)
  policy.py      policy validation and evaluation
  engine.py      propose, approve, deny, expire, execute, reconcile
  audit.py       the hash-chained event log
  replay.py      rebuild and verify from the log
  store.py       the SQLite schema
  executors.py   the fake tool executor
  cli.py         the command line (the only module that reads the clock)
  fixtures/      demo policy and synthetic scenarios modelled on G2 and G4
tests/           one file per area; every test names the invariant it covers
tools/           mutation_check.py
docs/            prd.md, DECISIONS.md, BACKLOG.md, PHASE2_PLAN.md
```

## Where it sits

Gatehouse is separate from the G0 shared capability layer (`shanelabountyai/g0-shared-layer`) and does not change G0's contracts. Its first consumers, in Phase 2, are meant to be the G2 Lead Triage Crew and the G4 Intake Desk.
