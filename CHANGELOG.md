# Changelog

All notable changes are listed here. The project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] — 2026-12-01
First public release.
- Guard pipeline: kill switch, configuration integrity, default-deny policy, approvals, budget reservation,
  time limit, settlement and audit for every action.
- Approvals bound to actor + action + parameters; single use; expiry; owner channels.
- Budget ledger with category, monthly and per-mission caps, alerts, suspension and hard stop.
- Missions with delegation limits, leases, retries with backoff, crash recovery and independent review.
- Orchestrator: plan → delegate → work → synthesize → review, every model call guarded.
- Tier-based model router; offline mock provider; OpenAI-compatible HTTP provider.
- Emergency controls: pause (global/department), security stop, stop-all, STOP file.
- Hash-chained audit log with verification; secret redaction; untrusted-content wrapping.
- Owner CLI (`oacc`), offline demo, example 12-agent organization, 80 tests.
