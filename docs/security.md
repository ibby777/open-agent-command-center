# Security model

## What it protects against

| Threat | Mitigation |
|---|---|
| An agent (or a prompt injection steering it) performs a sensitive action | Default-deny policy; owner-level actions need an approval bound to the exact parameters |
| An approval is replayed or stretched to cover something else | Approvals are single use, expire, and are bound to actor + action + params hash |
| An agent approves its own request, or a peer approves it | Requester can't decide; coordinator-level needs the coordinator or owner; owner-level only the owner on an owner channel |
| Runaway cost | Reserve-before-run ledger with category, monthly and mission caps; suspension and hard stop thresholds; reservations in `BEGIN IMMEDIATE` transactions so parallel jobs can't overshoot |
| Silent change of the rules | Pinned fingerprint over policy, budget, organization, models and rules; any change halts guarded actions |
| Covering tracks | Hash-chained audit log; `oacc audit verify` reports modified or deleted rows |
| Delegation storms and loops | Depth, children and loop limits; leases; bounded retries with exponential backoff |
| An incident in progress | Security stop by designated agents; only the owner resumes; STOP file works without the database |
| Secrets leaking into logs or deliverables | Redaction in the audit log and deliverables; API keys only read from environment variables at call time |
| Untrusted content (web pages, other agents' output) giving instructions | Wrapped in an unguessable boundary and labelled as data; injection phrases flagged in the audit log; and — the real defence — no output can bypass the guard |

## What it does NOT protect against (know these limits)

- **A compromised host or owner account.** Anyone who can write the database or the workspace as the
  owner's OS user can re-pin the configuration, edit state, or rewrite the whole audit chain from the
  start. The hash chain detects *partial* edits, not a full rewrite. For stronger guarantees: run agents as
  a separate OS user without write access to the workspace, set `OACC_PIN_FILE` to a file only the owner
  can write, and export audit hashes to an append-only store.
- **Code that bypasses the guard.** Only actions you route through `Guard.execute` are controlled.
  If you give an agent a raw shell or network access, the guard cannot see it.
- **The CLI channel is trust-on-terminal.** `local_cli` assumes the person at the terminal is the owner.
  If you add a remote owner channel (chat bot, web UI), you must authenticate it yourself.
- **Heuristic scanners.** Secret detection and prompt-injection flagging are pattern-based safety nets
  and will miss things.
- **Model output quality.** Review by another agent reduces but does not remove errors. Top-level results
  are reviewed by the owner by default for this reason.

## Recommended deployment

1. Run the orchestrator as a dedicated OS user that can read, but not write, `config/` and `constitution/`.
2. Set `OACC_PIN_FILE` to an owner-only file.
3. Put real tools behind `Guard.execute` with conservative cost estimates.
4. Start in `offline` mode; enable live models one at a time after verifying price and data-use terms.
5. Give live API keys a hard spending limit at the provider as a second, independent budget control.

Report vulnerabilities as described in [SECURITY.md](../SECURITY.md).
