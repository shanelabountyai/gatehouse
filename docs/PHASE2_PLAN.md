# Phase 2 plan — adapters for G2 and G4, and an operator view

**State: not started. This is the gate.** Phase 1 (the pure engine) is on branch `kickoff`. Nothing in G2, G4 or G0 has been touched. Phase 2 starts when Shane has answered the questions at the end.

## What Phase 2 is

Put Gatehouse between two real agents and the tools they already call, without changing what those agents decide, and give the operator one place to approve, deny and look back.

## What was read (read-only)

| Repo | Commit | What the agent really does |
|---|---|---|
| `g2-lead-triage-crew` | `7e7cbed` | `HubSpotClient` (`src/triage/hubspot.py`) is the whole surface: `get_contact`, `find_contacts`, `create_note` (kind `triage` or `draft`), `list_notes`. There is no send and no deal method. `safety.assert_synthetic` refuses a note on a contact that is not `@example.com`. `crew.py` writes the draft note, then the triage note, then records the measurement. |
| `g4-intake-desk` | `70af131` | `Desk` (`src/intake_desk/desk.py`) routes an intake to book, follow up or escalate. Tool-like effects: `Store.book_first_free` (a booking on a synthetic calendar), `Store.log_outbound` with kind `follow_up`, `booking_confirmation` or `owner_alert` on channel `sms`, `email` or `internal` (logged, never sent), and `Store.enqueue` into G4's own escalation queue, which the owner approves or rejects. |
| `g0-shared-layer` | `6f5e605` | Six capabilities and `health`. No approval gate, no permission tiers, no action idempotency. `audience.consent` is where consent is decided. |

## Proposed mapping

| Agent call | Gatehouse tool.action | Tier | Notes |
|---|---|---|---|
| G2 `get_contact`, `find_contacts`, `list_notes` | `hubspot.get_contact`, `.find_contacts`, `.list_notes` | read | `list_notes` is not in the Phase 1 demo catalogue; add it. |
| G2 `create_note` | `hubspot.create_note` | reversible_write | Payload carries the contact's email so the synthetic-only rule is a policy rule as well as G2's own guard. |
| G4 `book_first_free` | `calendar.book_slot` | reversible_write | The slot is chosen inside the store today; the adapter proposes the intake and contact, not a slot, unless the slot choice is pulled out first. |
| G4 `log_outbound` follow_up, booking_confirmation | `outbox.send_follow_up`, `.send_booking_confirmation` | reaches_people | Logged, not sent, today. The tier describes what the action would do if it were real. |
| G4 `log_outbound` owner_alert | `outbox.send_owner_alert` | reaches_people | Must not wait for an approval. |

## Order of work

1. **A0** Shane's answers below; decision rows.
2. **A1, A3** One policy file per agent, written from each agent's real rules, with scenario tests in this repo.
3. **A2** G2 adapter: a class with G2's `HubSpotClient` shape that wraps G2's own client, proposes each call, and executes it through an executor that calls the wrapped client. On a branch of `g2-lead-triage-crew`, draft PR, only with Shane's go. G2's existing tests must pass unchanged.
4. **A4, A5, A6** G4 adapter around the store calls; consent read from G0's `audience.consent` by the adapter; idempotency keys from intake id and outbound kind. On a branch of `g4-intake-desk`, draft PR, only with Shane's go.
5. **A7** Operator view.
6. **A8** Per-tool reconcile table.

## What the engine needs before adapters (small, in this repo)

- **A held action in a synchronous run.** Today `execute` on a pending hold is refused. The adapter needs a defined behaviour: return "pending" to the agent, which carries on and notes it; the action runs later when someone approves and something calls `execute` again. Phase 2 needs that "something" (a `gatehouse run-approved` command or a call from the operator view).
- **Executors per tool** with `execute` and `lookup`. For the fakes both agents already use, `lookup` is easy. For anything real it is the per-tool question in A8.
- **Consent as a fact, not a claim.** In the Phase 1 demo the payload carries `consent: true`, which the agent sets. In Phase 2 the adapter must ask G0 and put G0's answer in the payload, or the rule is decorative.
- **Payload size and content.** Note bodies and message bodies go into the audit log in full. They are synthetic today. Before any real data, decide whether the log keeps bodies or hashes of them.

## Risks

- **Two queues in G4.** G4 already has an escalation queue with approve and reject. Adding Gatehouse's hold queue beside it gives the operator two places to look unless one is chosen (Q2).
- **Changing G2 or G4 behaviour by accident.** Mitigation: their own test suites must pass unchanged, and the adapters default to policies that allow exactly what the agents do today.
- **G0 contract drift.** Mitigation: Gatehouse only calls G0's existing tools; no change to `contracts/`.
- **Demo data in a public repo.** Both agents are synthetic-only; Gatehouse stays synthetic-only.

## Out of Phase 2

Signed identities, notifications, anchoring the log outside the database, hosting anything, any real HubSpot call, any send.

## Questions that need Shane

One at a time. Each has options, a recommendation, and what happens if there is no answer.

**Q1. How do G2 and G4 call Gatehouse?** (PRD S-9)
(a) A pinned git dependency imported in-process; (b) an MCP server, like G0; (c) a local HTTP service.
Recommendation: (a). Both are Python and single-process. If no answer: (a).

**Q2. G4 has its own escalation queue. One queue or two?**
(a) Keep G4's queue for "the router is unsure" and use Gatehouse's only for "this action needs permission"; (b) move G4's escalations into Gatehouse holds; (c) leave G4 alone and gate only G2 first.
Recommendation: (a), and show both in the one operator view. If no answer: (c), the smallest change.

**Q3. When an action is held, what does the agent do?**
(a) Carry on, record "pending approval", and the action runs when approved; (b) stop the run for that lead or intake until decided; (c) treat a hold as a deny for that run.
Recommendation: (a). If no answer: (c), the safer one.

**Q4. What is the operator view?**
(a) The CLI as it is, plus a `watch` command; (b) a local web page served by the library on your machine; (c) a static page generated from the log, like G4's site, with approve and deny still on the CLI.
Recommendation: (c) for a portfolio piece that can be shown without hosting an approval endpoint, then (b). If no answer: (a).

**Q5. May the run open draft PRs on `g2-lead-triage-crew` and `g4-intake-desk`?**
Phase 2 cannot be done without touching them. Options: (a) yes, one draft PR on a `gatehouse-adapter` branch in each, never merged by the run; (b) no, keep the adapters in this repo and test them against copies of the agents' fakes.
Recommendation: (a) for G2 first, then G4. If no answer: (b).

**Q6. Where does each agent's policy live?**
(a) In this repo, one file per consumer; (b) in each consumer's repo.
Recommendation: (b): the team that owns the agent owns what it may do; this repo keeps the demo policy. If no answer: (a).

**Q7. Should Gatehouse events also go to G0's `observability` and `measurement`?**
(a) No, the Gatehouse log is the record; (b) yes, one event per decision through G0's existing tools, with no contract change.
Recommendation: (a) now. If no answer: (a).

**Q8. The answers to the ten "Decisions for Shane" in `docs/prd.md`** (S-1 to S-10), in particular S-1 (rule order), S-3 (who finishes an interrupted action) and S-10 (licence). Phase 2 builds on the defaults unless you change them.
