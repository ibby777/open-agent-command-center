# Contributing

Thanks for helping! Bug reports, docs fixes, tests and features are all welcome.

## Ground rules

- **Standard library only.** New runtime dependencies need a discussion in an issue first (see
  [ADR 0002](docs/decisions/0002-stdlib-sqlite.md)). Dev-only tools are fine in CI.
- **Security-relevant code needs tests for the deny path.** Any change to `guard.py`, `policy.py`,
  `approvals.py`, `ledger.py`, `killswitch.py`, `missions.py` or `audit.py` must include tests for what is
  refused, not only for what is allowed.
- **No network in tests.** Use the mock provider or an injected opener (see `tests/test_config_router_providers.py`).
- **Never commit secrets, real customer data or personal data** — not even in tests. Fake credentials in
  tests must be built at runtime (`"ghp_" + "a" * 30`) or marked with `# oacc-scan: allow`.
- Timestamps are stored in UTC. Money is integer minor units.

## Development setup

```sh
git clone https://github.com/ibby777/open-agent-command-center.git
cd open-agent-command-center
PYTHONPATH=src:tests python3 -m unittest discover -s tests -v   # run the tests
PYTHONPATH=src python3 -m oacc scan .                           # secret scan
PYTHONPATH=src python3 -m oacc demo                             # end-to-end smoke test
```

## Pull requests

1. Open an issue first for anything bigger than a small fix, so we can agree on the approach.
2. Branch from `main`, keep the change focused, and add or update tests and docs.
3. Make sure CI passes (tests on Linux/macOS/Windows, Python 3.11–3.13, secret scanning).
4. Describe what changed, why, and what you did **not** test.
5. Add a line to `CHANGELOG.md` under *Unreleased*.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).
