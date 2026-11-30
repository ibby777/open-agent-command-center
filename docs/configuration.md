# Configuration

A workspace is a directory (default `./oacc-workspace`, or `$OACC_HOME`, or `--home`) created by
`oacc init`:

```
config/agents.toml      organization: owner, coordinator, departments, agents      (pinned)
config/policy.toml      action levels, approvals, controls, delegation, execution  (pinned)
config/budget.toml      currency, caps, thresholds, categories                     (pinned)
config/models.toml      tiers, providers, models                                   (pinned)
constitution/rules.md   rules given to every agent                                 (pinned)
var/                    database, deliverables, STOP file (state — keep out of git)
```

After editing any pinned file, every guarded action halts until you review the change and run
`oacc policy pin`. `oacc policy check` shows whether the files match the pinned fingerprint.

## agents.toml

```toml
[organization]
name = "My Org"
owner = "owner"               # the human; never an agent id
coordinator = "coordinator"   # a head that reports to the owner

[departments.research]
name = "Research"
head = "research-lead"

[agents.research-lead]
title = "Research Lead"
department = "research"
kind = "head"                 # head | specialist
reports_to = "coordinator"
default_tier = "standard"     # a tier from models.toml
focus = "What this agent is for (goes into its system prompt)."
keywords = ["research", "market"]   # optional: used by the mock planner to pick departments
```

Rules checked on load: ids are lowercase (`a-z 0-9 - _`), one head per department, specialists report to
their department head, heads report to the coordinator (or owner), tiers exist.

## policy.toml

- `[actions]` — `name = "autonomous" | "coordinator" | "owner" | "forbidden"`. Unlisted ⇒ denied.
- `[approvals]` — `default_ttl_hours`, `owner_channels`.
- `[controls]` — which agents may `pause` and which may trigger a `security_stop`.
- `[delegation]` — `max_depth`, `max_children_per_mission`, `max_attempts_default`,
  `retry_backoff_seconds`, `lease_seconds`.
- `[missions]` — `default_budget_cents`, `max_subtasks_per_plan`, `review_terms` (objectives containing
  them are created `blocked` until the owner releases them).
- `[review]` — `owner_reviews_top_level`.
- `[execution]` — `default_timeout_seconds`, `max_timeout_seconds`.

## budget.toml

Amounts are integer minor units (cents). `usd_rate` converts USD model prices into your currency.
`suspend_nonessential_at` and `hard_stop_at` are fractions of each cap. A category with
`requires_owner_unlock = true` can only be spent through an owner-approved `use_emergency_reserve`.

## models.toml

```toml
tiers = ["routine", "standard", "advanced"]       # weakest -> strongest

[providers.local]
kind = "openai_compatible"
base_url = "http://127.0.0.1:11434/v1"           # Ollama, llama.cpp, vLLM, or a hosted gateway
api_key_env = ""                                  # name of the env var holding the key; "" = no key
# timeout_seconds = 120
# extra_body = { temperature = 0.2 }

[[models]]
id = "llama3.1:8b"
provider = "local"
tier = "routine"
context_tokens = 8000
input_usd_per_mtok = 0.0
output_usd_per_mtok = 0.0
privacy = "local"            # any | no_training | zdr | local
speed = "medium"             # fast | medium | slow
enabled = true
verified = true              # only after checking price and terms on the provider's page
priority = 1                 # 2 = backup, used only when every priority-1 candidate is unavailable
```

`oacc models` shows which model each tier routes to; `oacc models mode live|offline` switches between
the mock models and real ones. The mode is stored in the database and audited.

## Environment variables

| Variable | Meaning |
|---|---|
| `OACC_HOME` | Workspace directory |
| `OACC_PIN_FILE` | Keep the pinned fingerprint in this file (make it writable only by the owner) |
| *your key variable* | API key for a live provider, named by `api_key_env` |
