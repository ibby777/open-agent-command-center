# AGENTS.md — rules for AI coding agents working on this repository

## Project
- Open Agent Command Center — `ibby777/open-agent-command-center` (MIT). Maintainers make final decisions.
- Stack: Python ≥ 3.11, **standard library only**, SQLite (WAL).
- Test: `PYTHONPATH=src:tests python3 -m unittest discover -s tests`
- Demo / smoke test: `PYTHONPATH=src python3 -m oacc demo`
- Secret scan: `PYTHONPATH=src python3 -m oacc scan .`

## Workflow
- One branch per task (`<tool>/<topic>`), PR into `main`; only maintainers merge.
- Read `docs/DEVLOG.md` before starting; add a dated entry when done.
- Never commit secrets, personal data or real customer data. Fake credentials in tests are built at
  runtime or marked `# oacc-scan: allow`.
- Changes to `guard.py`, `policy.py`, `approvals.py`, `ledger.py`, `killswitch.py`, `missions.py` or
  `audit.py` need tests for the deny/failure path.
- No network calls in tests. Say clearly what was not tested.
