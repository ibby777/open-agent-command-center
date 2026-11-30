"""SQLite persistence: WAL mode and explicit IMMEDIATE transactions for every state change."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS control (
    key TEXT PRIMARY KEY,          -- 'global' or 'department:<id>'
    state TEXT NOT NULL,           -- running | paused | stopped
    set_by TEXT NOT NULL,
    reason TEXT,
    kind TEXT,                     -- pause | stopall | security_stop | resume
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS missions (
    id TEXT PRIMARY KEY,
    objective TEXT NOT NULL,
    objective_hash TEXT NOT NULL,
    department TEXT NOT NULL,
    agent TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 3,      -- 1 critical .. 4 low
    budget_cents INTEGER NOT NULL DEFAULT 0,
    actual_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,                     -- queued|running|review|reviewing|completed|failed|blocked|paused|cancelled
    stage TEXT NOT NULL DEFAULT 'plan',       -- plan | synthesize
    dependencies TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    deliverables TEXT NOT NULL DEFAULT '[]',
    quality_review TEXT,
    parent_id TEXT REFERENCES missions(id),
    root_id TEXT,
    depth INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    essential INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    not_before TEXT,
    lease_owner TEXT,
    lease_expires TEXT,
    last_error TEXT,
    review_flags TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_agent_status ON missions(agent, status);
CREATE INDEX IF NOT EXISTS idx_missions_parent ON missions(parent_id);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    requested_by TEXT NOT NULL,
    action TEXT NOT NULL,
    params_json TEXT NOT NULL,
    params_hash TEXT NOT NULL,
    reason TEXT,
    required_level TEXT NOT NULL,             -- coordinator | owner
    mission_id TEXT,
    estimate_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,                     -- pending|approved|denied|expired|consumed
    decided_by TEXT,
    decided_via TEXT,
    decision_note TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period TEXT NOT NULL,                     -- YYYY-MM
    category TEXT NOT NULL,
    department TEXT,
    agent TEXT,
    mission_id TEXT,
    description TEXT,
    estimate_cents INTEGER NOT NULL,
    actual_cents INTEGER,
    actual_exact_cents REAL,
    status TEXT NOT NULL,                     -- open | settled | released
    essential INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    settled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_res_period_cat ON reservations(period, category, status);

CREATE TABLE IF NOT EXISTS alerts_sent (
    period TEXT NOT NULL, scope TEXT NOT NULL, threshold REAL NOT NULL,
    PRIMARY KEY (period, scope, threshold)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,                      -- info | warning | critical
    audience TEXT NOT NULL,                   -- comma list of roles/agent ids
    message TEXT NOT NULL,
    delivered_at TEXT
);

CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    agent TEXT NOT NULL,
    mission_id TEXT,
    purpose TEXT,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_cents REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    details TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


class LockedConnection(sqlite3.Connection):
    """Connection shareable with the guard's worker thread; tx() serializes transactions via a lock."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tx_lock = threading.RLock()


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None,
                           check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """IMMEDIATE transaction: takes the write lock up front, so check-then-write is atomic."""
    lock = getattr(conn, "tx_lock", None) or threading.RLock()
    with lock:
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")


def next_id(conn: sqlite3.Connection, prefix: str, when: datetime | None = None) -> str:
    """Human-readable unique id, e.g. M-20260101-0001. Must be called inside tx()."""
    day = (when or utcnow()).strftime("%Y%m%d")
    name = f"{prefix}-{day}"
    conn.execute(
        "INSERT INTO counters(name, value) VALUES (?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1", (name,))
    value = conn.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()[0]
    return f"{name}-{value:04d}"


def get_meta(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value))


def notify(conn, level: str, audience: str, message: str) -> None:
    conn.execute("INSERT INTO notifications(ts, level, audience, message) VALUES (?, ?, ?, ?)",
                 (iso(utcnow()), level, audience, message))
