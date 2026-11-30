# Open Agent Command Center

[![CI](https://github.com/ibby777/open-agent-command-center/actions/workflows/ci.yml/badge.svg)](https://github.com/ibby777/open-agent-command-center/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

**A governance runtime for teams of AI agents.** It puts one enforcement point between your agents and the
world, so that a team of agents can plan, delegate and work — while a human keeps the final say over
money, publishing, deployments and anything else that matters.

Most agent frameworks focus on *what agents can do*. This project focuses on *what they are allowed to
do, what it costs, and who can stop them*:

| Control | What you get |
|---|---|
| **Policy (default deny)** | Every action has a level: `autonomous`, `coordinator`, `owner` or `forbidden`. Unknown actions are denied. |
| **Human approvals** | Approvals are bound to the exact action **and parameters**, single use, expiring, and can't be granted by the requester or a peer. |
| **Budgets** | Estimate → reserve → settle ledger with per-category and monthly caps, per-mission budgets, alerts, a non-essential suspension threshold and a hard stop. Concurrent jobs can't jointly overshoot. |
| **Delegation** | A coordinator splits missions across department heads, heads delegate to specialists. Depth limits, loop detection, leases, retries, crash recovery, and sub-budgets that must fit the parent. |
| **Independent review** | No agent accepts its own work: specialists are reviewed by their head, heads by the coordinator, top-level results by you. |
| **Emergency controls** | Pause (global or per department), security stop (by designated agents), stop-all (owner only). Only the owner resumes after a stop. A `STOP` file halts everything even if the database is unavailable. |
| **Tamper-evident config** | Policy, budget, organization, models and rules are fingerprinted. Any edit halts all guarded actions until the owner re-pins. |
| **Audit log** | Append-only, SHA-256 hash-chained; `oacc audit verify` detects edited or deleted rows. Secrets are redacted before they are written. |
| **Model routing** | Agents ask for a *tier*, not a model. The router picks the cheapest enabled, price-verified model that meets tier, context size and privacy; backups take over when a model fails. |
| **Offline by default** | A deterministic mock model runs the whole pipeline with no network, no API key and zero cost. Any OpenAI-compatible endpoint (hosted or local, e.g. Ollama) can be switched on later. |

Pure Python standard library + SQLite. No dependencies to audit, nothing to install but Python 3.11+.

## Quick start (2 minutes, free, offline)

```sh
git clone https://github.com/ibby777/open-agent-command-center.git
cd open-agent-command-center
python3 -m pip install .          # or: export PYTHONPATH=src and use `python3 -m oacc`
oacc demo                          # guided tour of every control in a temporary workspace
```

The demo shows a mission flowing from the owner to the coordinator, through two departments and four
specialists and back through review, then exercises approvals, default deny, budget limits, the security
stop, config tampering and audit tampering.

Try it yourself:

```sh
oacc init                                   # creates ./oacc-workspace with an example organization
oacc team                                   # 12 generic agents in 5 departments
oacc mission create --agent coordinator \
     --objective "Research competitors and draft a launch announcement" --budget 1.00
oacc run                                    # orchestrate until idle (mock model, $0)
oacc mission list
oacc mission show M-YYYYMMDD-0001 --output  # read the result, then:
oacc review M-YYYYMMDD-0001 --accept

oacc act --agent writer --action publish_external --params '{"post": "launch"}'
#   -> APPROVAL REQUIRED: approval A-... requested
oacc approvals list
oacc approvals approve A-...
oacc act --agent writer --action publish_external --params '{"post": "launch"}' --approval A-...

oacc security-stop --reason "testing"      # everything halts
oacc resume
oacc audit verify
oacc budget
```

## Using it in your own code

The guard wraps any function, so you can put your own tools behind the same controls:

```python
from oacc.config import Workspace
from oacc.guard import CostEstimate
from oacc.runtime import Runtime
from oacc.errors import ApprovalRequired

rt = Runtime.open(Workspace.resolve("oacc-workspace"))

def send_newsletter(ctx):
    ...                      # your real side effect
    ctx.report_cost(3)       # actual cost in cents (optional)

try:
    rt.guard.execute("content-lead", "send_external_message", {"list": "customers", "issue": 12},
                     send_newsletter, estimate=CostEstimate("tools", 5))
except ApprovalRequired as exc:
    print("waiting for the owner:", exc.approval_id)
```

To use a real model, add an OpenAI-compatible provider in `config/models.toml` (see the commented
example: a local Ollama server needs no key), mark the model `verified = true` once you have checked its
price and terms, run `oacc policy pin`, then `oacc models mode live`.

## Documentation

- [Installation](docs/installation.md)
- [Architecture](docs/architecture.md) — components, guard pipeline, mission lifecycle, data model
- [Configuration](docs/configuration.md) — organization, policy, budget, models, rules
- [Security model](docs/security.md) — threat model, guarantees and known limits
- [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [Changelog](CHANGELOG.md)

## Status

`0.1.0` — alpha. The governance core is complete and tested (see `tests/`); interfaces may still change
before 1.0. It has not had an external security audit: read [docs/security.md](docs/security.md) before
relying on it to protect real money or systems.

## License

[MIT](LICENSE)
