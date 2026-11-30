# 0001 — Own enforcement layer instead of trusting the agent framework

Status: accepted

## Context
Agent frameworks decide *how* agents think and call tools. Their permission features, where they exist,
are usually prompts or per-tool flags that the model or the framework itself can route around.

## Decision
All side effects go through one small, framework-independent function, `Guard.execute`, that checks the
kill switch, configuration integrity, policy, approvals and budget before running anything, and audits the
result. Orchestration (which model plans, how work is split) is kept separate and replaceable.

## Consequences
- Any orchestrator — the built-in one or an external framework — can be governed by wrapping its tools.
- The guard must stay small and heavily tested; every behaviour change needs a test for the deny path.
- Actions not routed through the guard are not governed (documented in docs/security.md).
