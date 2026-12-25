# PRD — Gatehouse (agent control plane)

Build log for Shane LaBounty (Lab Intelligence). Status: Phase 1 built on branch `kickoff`; not deployed; see `NEXT.md`.

## One line

Agents are easy; governing what an agent is allowed to do is the hard part. Gatehouse is the policy gate between an AI agent and the tools it calls.

## Who it is for

- **The reviewer** (a hiring lead for a senior AI-transformation role): wants to see that the owner can reason about agent risk as engineering, not as a slide. Reads the README, runs the tests, reads the invariants.
- **The operator** (Shane, later a client's ops lead): approves or denies held actions, and can prove afterwards what happened and why.
- **The agent builder** (Shane, on G2 and G4): wants one call, `propose`, that answers allow, hold or deny with a reason the agent can show, and one call, `execute`, that is safe to retry.

## The problem

G2 (Lead Triage Crew) and G4 (Intake Desk) each carry their own guard code: G2 blocks sends with a hook and writes notes only on synthetic contacts; G4 logs outbound messages instead of sending them and has its own escalation queue. Each guard is correct for its agent and is written again for the next one. None of them answers, in one place: who allowed this action, under which rule, was a human asked, did it run once, and can that be proved later.

The G0 shared layer does not cover this. Checked at `g0-shared-layer` `6f5e605`: it has no approval gate, no permission tiers and no action idempotency. Gatehouse is a separate project and does not change G0's contracts.

## What is in

1. A **policy model**: rules as versioned data; a decision of allow, hold or deny with a rule id and a plain reason; fail closed.
2. An **approval queue**: a hold waits for a named human, expires, is bound to the exact action and policy, cannot be self-approved, and is single-use.
3. **Idempotent execution**: intent recorded before the tool call, result after; one idempotency key, at most one execution, through crashes and concurrent attempts.
4. An **audit trail**: append-only, hash-chained; a `replay` command rebuilds every decision from the log and names any tampering.
5. A **fake tool executor** and **synthetic scenarios** modelled on what G2 and G4 really do.
6. A **library and a CLI**. SQLite, one file.

## What is out (Phase 1)

- Adapters for G2 and G4; any change to G2, G4 or G0.
- Any web UI or operator view.
- Any live model call, API key or provider SDK. The gate is deterministic code.
- Any call to HubSpot or another real system. Any real person or company.
- Hosting, deployment, authentication of callers, multi-tenant use, notifications to approvers.
- Proving *who* a caller is. In Phase 1 the agent id and the approver name are strings the caller supplies; the engine enforces the rules about them, not their authenticity (see S-4).

## Domain model

| Thing | What it is |
|---|---|
| **Action** | What an agent proposes: `agent`, `tool`, `action`, `payload` (a JSON object), `effect` (the declared effect tier) and `idempotency_key`. |
| **Effect tier** | `read` · `reversible_write` · `reaches_people` · `irreversible`. Declared by the agent, checked against the policy's tool catalogue. |
| **Policy** | Data with a `version`: the known agents, the named approvers, the tool catalogue (tool → action → tier), the rules, and a default hold lifetime. Its **digest** is the SHA-256 of its canonical JSON. |
| **Rule** | `id`, `agent`, `tool`, `action` (each exact or `*`), `when` (conditions on payload fields, for example an amount threshold or a recipient count), `decision`, `reason`, optional `hold_ttl_seconds`. |
| **Decision** | `allow`, `hold` or `deny`, with the rule id, a plain reason, and the policy version and digest it was made under. |
| **Approval request** | Created by a hold: `request_id`, the action hash, the policy digest, who asked, `expires_at`, and a status (`pending`, `approved`, `denied`, `expired`, `voided`). |
| **Action hash** | SHA-256 of the canonical JSON of the whole action (agent, tool, action, effect, payload, idempotency key). |
| **Execution** | One row per idempotency key: started (intent), then succeeded or failed; or, after a crash, reconciled or abandoned by a named human. |
| **Event** | One row of the audit log: `seq`, `ts`, `type`, `action_id`, `body`, `prev_hash`, `hash`. |

Action states: `denied` · `allowed` · `held` → `approved` / `rejected` / `expired` / `voided` · `executing` → `succeeded` / `failed` / `abandoned`.

## Invariants

Each one has at least one test carrying its id (`tests/`, marker `inv`); a test fails if any id below has no test.

- **INV-1 Fail closed.** No policy, an unknown agent, an unknown tool, an unknown action, an unparseable or malformed proposal, a declared tier that differs from the catalogue, a condition that cannot be evaluated, or no matching rule is `deny`. Never `allow`.
- **INV-2 Every decision is explained and deterministic.** A decision carries the outcome, a rule id, a plain reason and the policy version and digest. The same action under the same policy gives the same decision.
- **INV-3 The most restrictive matching rule wins, and an irreversible action is never auto-allowed.** deny beats hold beats allow; an `allow` on an `irreversible` action becomes `hold`.
- **INV-4 A hold expires.** A hold creates exactly one request with an expiry. At or after the expiry it is denied: it cannot be approved and the action cannot run.
- **INV-5 An approval is bound to the exact action and policy.** Any change to the action, or to the policy, needs a new proposal and a new approval.
- **INV-6 No self-approval.** Only a human named in the policy can approve or deny. The requesting agent identity, and any agent identity, never can.
- **INV-7 An approval is single-use.** It authorizes one execution of one action.
- **INV-8 Nothing runs without authority.** An action runs only after an `allow` decision or a valid, unexpired approval. A denied, pending, rejected, expired or voided action never reaches the tool.
- **INV-9 Intent before, result after; a crash never causes a second execution.** The engine records the start before calling the tool and the result after. A retry after a crash at any point does not call the tool again.
- **INV-10 One idempotency key, at most one execution.** Also under two concurrent attempts. A completed action returns its recorded result; it cannot be replayed. A key reused with a different action is denied.
- **INV-11 The audit log is append-only and hash-chained,** and each state change is written in the same transaction as its event.
- **INV-12 Replay rebuilds every decision from the log alone** and verifies the chain. Tampering with any row is detected and the row is named.
- **INV-13 No wall clock in the engine.** `now` is an argument everywhere, must be timezone-aware, and must not run backwards.
- **INV-14 Synthetic only, no outside calls.** Fixtures use invented people on `example.com`; the package imports no network or provider library.

## Phases

| Phase | What | State |
|---|---|---|
| 0 | Scaffold: `pyproject.toml`, `uv.lock`, CI, an empty passing test run. | built |
| 1 | The pure engine: policy, approval queue, idempotent execution, audit and replay, fake executor, scenarios, CLI. | built |
| 2 | Adapters for G2 and G4, and an operator view of the queue and the log. **Gate: needs Shane's answers in `docs/PHASE2_PLAN.md`.** | not started |
| 3 | Caller identity (signed agent and approver identity), notification of approvers, anchoring the log head outside the database. | not started |
| 4 | Policy authoring: a dry-run of a new policy against the recorded log before it is loaded; per-rule approver groups; two-person approval. | not started |

## Acceptance criteria

### Phase 0
- **P0-1** `uv sync --frozen` succeeds from the committed `uv.lock`.
- **P0-2** `uv run pytest` runs and passes.
- **P0-3** CI runs both on push and pull_request with `permissions: contents: read`.

### Phase 1
- **P1-1 Policy.** Rules are data with a version; a decision is allow, hold or deny with a rule id and reason; every fail-closed case in INV-1 is denied. (INV-1, INV-2, INV-3)
- **P1-2 Approval queue.** Hold creates a request with an expiry; a named human approves or denies; expiry denies; a payload or policy change needs a new approval; no self-approval; single-use. (INV-4 to INV-8)
- **P1-3 Idempotent execution.** Intent before, result after; crash-point tests at each point show at most one tool call; a completed action cannot be replayed; two concurrent attempts give one execution. (INV-9, INV-10)
- **P1-4 Audit.** Append-only hash chain covering proposal, decision, hold, approval or denial, expiry, execution start and result; `replay` rebuilds every decision and names a tampered row. (INV-11, INV-12)
- **P1-5 Fake executor and scenarios** modelled on G2 and G4 actions, invented people on `example.com`, no real system called. (INV-14)
- **P1-6 Tests.** At least one test per invariant; `now` is an argument everywhere. (INV-13)
- **P1-7 README** for a reviewer with a CLI walk-through of one held action being approved and executed, and a scope-honesty block.

### Phase 2 (draft; see `docs/PHASE2_PLAN.md`)
- **P2-1** G2's note write and G4's booking and outbound log go through `propose` and `execute` on a branch of each repo, with their existing tests still passing unchanged.
- **P2-2** A held action from each agent can be approved in the operator view and then runs once.
- **P2-3** G0's contracts are unchanged.

## Decisions for Shane

Each is one question. The default is what Phase 1 is built on; changing it is a policy or code change named in the row. Decision rows are in `docs/DECISIONS.md`.

### S-1 When several rules match, which wins?
- Options: (a) the most restrictive matching rule; (b) the first matching rule in file order, like a firewall.
- Recommendation: (a). A misplaced rule can then only make the gate stricter, never looser.
- Default built on: (a) (D-7). Cost: an `allow` rule needs its exceptions written as conditions, not as an earlier rule.

### S-2 Should every action that reaches other people be held, whatever the rules say?
- Options: (a) no built-in floor for `reaches_people`, rules decide; (b) a floor: never auto-allowed, like `irreversible`.
- Recommendation: (a) for now, with the demo policy holding customer messages that lack consent or go to more than one recipient. G4's owner alert on an emergency must not wait for an approval.
- Default built on: (a). Only `irreversible` has a floor (D-9).

### S-3 After a crash between "started" and "result", who finishes the action?
- Options: (a) a named human reconciles: the engine asks the tool whether the key ran, records the result if it did, abandons it if not, and never calls the tool again; (b) the engine re-sends automatically when the tool itself accepts an idempotency key.
- Recommendation: (a) in Phase 1. (b) is safe only for tools that honour idempotency keys, which is a per-tool fact for Phase 2.
- Default built on: (a) (D-15). What this means: Gatehouse guarantees at most one execution, not exactly one.

### S-4 Who may approve?
- Options: (a) one flat list of named approvers in the policy; (b) approvers per rule; (c) two different approvers for `irreversible`.
- Recommendation: (a) now, (b) and (c) in Phase 4. Names are not authenticated in Phase 1.
- Default built on: (a) (D-10, D-14).

### S-5 How long does a hold live, and does an approval expire too?
- Options: the default lifetime is a policy field; an approved but not yet executed action either (a) expires at the same time as the request or (b) stays valid.
- Recommendation: (a). An approval is consent to act now, not later.
- Default built on: (a); the demo policy uses 3600 seconds, with 900 for the refund rule (D-13). Those numbers are placeholders for you to set.

### S-6 What happens to waiting work when the policy changes?
- Options: (a) pending holds, unused approvals and unexecuted allows are voided and must be proposed again; (b) they keep the policy they were decided under.
- Recommendation: (a). The safer reading of "bound to the policy version".
- Default built on: (a) (D-12).

### S-7 What if the agent declares a different effect tier than the catalogue?
- Options: (a) deny; (b) take the stricter of the two and continue.
- Recommendation: (a). A mismatch means the agent and the policy disagree about what the action does.
- Default built on: (a) (D-6).

### S-8 Where is the log's head hash kept?
- Options: (a) nowhere outside the database (today); (b) written to a git commit or another system on a schedule.
- Recommendation: (b) in Phase 3. Without it, someone who can rewrite the whole file can rewrite the whole chain; replay still catches a changed decision, because it re-evaluates each one, but not a deleted tail unless you pass `--expect-head`.
- Default built on: (a) plus `gatehouse head` and `replay --expect-head` (D-19).

### S-9 How do G2 and G4 call Gatehouse in Phase 2?
- Options: (a) as a pinned git dependency, imported in-process; (b) as an MCP server like G0; (c) as a local HTTP service.
- Recommendation: (a) first. Both agents are Python and single-process; (b) only if an n8n build must use it.
- Default built on: none, Phase 2 is not started. See `docs/PHASE2_PLAN.md`.

### S-10 Licence and repository
- Options: add a licence (G0 declares MIT in its `pyproject.toml`), or none.
- Recommendation: MIT, to match G0, if you intend others to read and reuse it.
- Default built on: no licence file and no licence field. I did not choose one for you.
