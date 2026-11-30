# Roadmap

Direction, not promises. Ideas and help are welcome in issues.

## 0.1 — Governance core (released)
- [x] Default-deny policy with four authority levels
- [x] Parameter-bound, single-use, expiring approvals
- [x] Reserve → settle budget ledger with caps, alerts, suspension and hard stop
- [x] Missions: delegation limits, leases, retries, crash recovery, independent review
- [x] Pause / security stop / stop-all; STOP file
- [x] Pinned configuration fingerprint; hash-chained audit log
- [x] Tier-based model routing with backups; mock + OpenAI-compatible providers
- [x] Offline demo and owner CLI

## 0.2 — Integrations
- [ ] Python API docs and a `guarded_tool` decorator for wrapping existing tools
- [ ] Adapters for popular agent frameworks (wrap their tools in `Guard.execute`)
- [ ] MCP server exposing guarded actions and approval requests
- [ ] Native Anthropic Messages API provider alongside the OpenAI-compatible one
- [ ] Streaming responses and token-accurate cost reporting per provider

## 0.3 — Operations
- [ ] Local web console: missions, approvals, budget, audit, kill switch (read-only by default)
- [ ] Authenticated remote owner channels (e.g. chat bots) with replay protection
- [ ] Background worker service with heartbeats and graceful shutdown
- [ ] Audit hash export to an append-only external store
- [ ] Scheduled routines (daily briefings, weekly reviews) under budget

## Later
- [ ] Pluggable storage (PostgreSQL) for multi-host deployments
- [ ] Sandboxed code execution provider
- [ ] Lessons/retrospectives memory shared across missions
- [ ] Policy simulation: dry-run a change against recorded history
- [ ] Packaging on PyPI
