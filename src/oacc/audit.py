"""Append-only, hash-chained audit log. `verify()` detects edited, inserted or deleted rows."""
from __future__ import annotations

import hashlib
import json

from .db import iso, tx, utcnow
from .secretscan import redact

GENESIS = "0" * 64


def _digest(prev: str, ts: str, actor: str, event: str, details: str) -> str:
    return hashlib.sha256("\x1f".join([prev, ts, actor, event, details]).encode()).hexdigest()


def log(conn, actor: str, event: str, **details) -> None:
    payload = redact(json.dumps(details, sort_keys=True, default=str))
    with tx(conn):
        row = conn.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        prev = row[0] if row else GENESIS
        ts = iso(utcnow())
        conn.execute(
            "INSERT INTO audit(ts, actor, event, details, prev_hash, hash) VALUES (?,?,?,?,?,?)",
            (ts, actor, event, payload, prev, _digest(prev, ts, actor, event, payload)))


def verify(conn) -> tuple[bool, str]:
    prev = GENESIS
    expected_id = None
    count = 0
    for row in conn.execute("SELECT * FROM audit ORDER BY id"):
        if expected_id is not None and row["id"] != expected_id:
            return False, f"gap before audit row {row['id']} (row deleted?)"
        if row["prev_hash"] != prev:
            return False, f"chain broken at audit row {row['id']}"
        if _digest(prev, row["ts"], row["actor"], row["event"], row["details"]) != row["hash"]:
            return False, f"audit row {row['id']} was modified"
        prev = row["hash"]
        expected_id = row["id"] + 1
        count += 1
    return True, f"audit chain intact ({count} entries)"


def recent(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
