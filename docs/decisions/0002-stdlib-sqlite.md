# 0002 — Standard library and SQLite only

Status: accepted

## Context
A governance layer is security-relevant code. Every dependency is code to audit and a supply-chain risk.

## Decision
Use only the Python standard library (3.11+ for `tomllib`) and SQLite in WAL mode with explicit
`BEGIN IMMEDIATE` transactions for every check-then-write.

## Consequences
- Installation is trivial and the whole runtime can be read in an afternoon.
- One SQLite database serves a single host well; multi-host deployments would need another store
  behind the same interfaces (see ROADMAP).
- HTTP providers use `urllib`; streaming responses are not supported yet.
