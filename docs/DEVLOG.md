# Development log

Newest entry first. Each entry: date, author/tool, branch/PR, what changed, why, what was not tested, next step.

## 2026-12-01 — v0.1.0 initial public release
- What: governance core, orchestrator, mock + OpenAI-compatible providers, CLI, demo, docs, CI.
- Tested: 80 unit/integration tests (offline), demo end to end, secret scanning.
- Not tested: live model providers against a real endpoint (covered only by tests with an injected HTTP opener).
- Next: see ROADMAP.md 0.2.
