# Architecture

```
 Owner (human) ── oacc CLI (owner channel) ─────────────────────────────┐
                                                                        ▼
 ┌──────────────────────────────── oacc runtime ─────────────────────────────────┐
 │  Orchestrator  plan → delegate → work → synthesize → review                    │
 │        │ every model call and tool action                                      │
 │        ▼                                                                       │
 │  Guard.execute(actor, action, params, fn)                                      │
 │    1 KillSwitch   2 Integrity   3 Policy   4 Approvals   5 Ledger   6 run+timeout   7 settle+Audit
 │        │                                                                       │
 │  Missions (leases, retries, delegation limits)   Router → Providers (mock | OpenAI-compatible)
 └────────┼───────────────────────────────────────────────────────────────────────┘
          ▼
   SQLite (WAL): missions · approvals · reservations · control · audit (hash chain) · notifications · model_usage
   Workspace files: config/*.toml + constitution/rules.md (pinned) · var/deliverables/*.md · var/STOP
```

## Modules (`src/oacc/`)

| Module | Responsibility |
|---|---|
| `config.py` | Workspace layout, TOML loading, SHA-256 fingerprint of the pinned files |
| `db.py` | Schema, WAL, `BEGIN IMMEDIATE` transactions, human-readable ids, notification outbox |
| `registry.py` | Organization: owner, coordinator, departments, heads, specialists; validation |
| `policy.py` | Action levels (default deny) and who may delegate to whom |
| `approvals.py` | Approval requests bound to action + params hash; single use; expiry; approver checks |
| `ledger.py` | Reserve → settle cost ledger; category/total/mission caps; alerts; reports |
| `killswitch.py` | Pause / resume / security stop / stop-all; database flag + STOP file |
| `guard.py` | The enforcement pipeline (below) |
| `missions.py` | Mission lifecycle, leases, retries, crash recovery, delegation limits, review rules |
| `router.py` | Tier-based model selection: cost, context, privacy, backups, temporary unavailability |
| `providers.py` | Offline mock provider and a generic OpenAI-compatible HTTP provider |
| `orchestrator.py` | Runs missions: planning, delegation, work, synthesis and independent review |
| `audit.py` | Append-only hash-chained log with verification |
| `secretscan.py` / `untrusted.py` | Secret detection/redaction; wrapping and flagging untrusted content |
| `runtime.py` | Wires the components for one workspace |
| `cli.py` / `demo.py` | Owner CLI and the offline demo |

## Guard pipeline

Every agent action — including each model call made by the orchestrator — goes through
`Guard.execute`:

1. **Kill switch** — STOP file, then global state, then the actor's department state.
2. **Integrity** — the fingerprint of policy, budget, agents, models and rules must equal the one the
   owner pinned. Otherwise everything halts.
3. **Policy** — unknown actor or action ⇒ deny; `forbidden` ⇒ deny; `coordinator`/`owner` ⇒ approval.
4. **Approval** — if none is supplied, one is requested and the action is refused with
   `ApprovalRequired`. A supplied approval must match actor, action and the exact parameters, have the
   right level, be approved, unexpired and unused.
5. **Budget reservation** — the conservative estimate is reserved against the category cap, the monthly
   cap and the mission budget. The reservation happens *before* the approval is consumed, so a budget
   refusal never burns a single-use approval.
6. **Execution** with a time limit.
7. **Settlement** — the actual cost reported by the action (or the estimate if none) is settled, and
   start/finish/block events are audited.

## Mission lifecycle

```
queued ──claim (lease)──> running ──submit──> review ──accept──> completed
   ▲                         │  │                 │
   │      fail (retry/backoff)│  └─delegate──> queued (stage=synthesize, waits for children)
   └──────────────────────────┘                    └─reject──> queued (until max_attempts → failed)
blocked (review terms) ──owner releases──> queued          cancelled / paused by owner or coordinator
```

- **Leases** — a worker owns a running mission until its lease expires; expired leases are recovered on
  every orchestrator step (crash recovery).
- **Delegation** — the coordinator delegates to heads, heads to their specialists. Limits: depth,
  children per mission, no loops (same agent + same normalized objective in the ancestor chain), and
  child budgets must fit what the parent has left.
- **Review** — specialist → their head; head → coordinator; coordinator's top-level mission → owner.

## Data

All state lives in `var/oacc.db` (SQLite, WAL). Deliverables are Markdown files in `var/deliverables/`,
with secrets redacted before writing. Timestamps are stored in UTC. The database is the source of truth;
the STOP file is a redundant halt signal.

## Design decisions

- [0001 — Own enforcement layer instead of trusting the agent framework](decisions/0001-own-enforcement-layer.md)
- [0002 — Standard library and SQLite only](decisions/0002-stdlib-sqlite.md)
