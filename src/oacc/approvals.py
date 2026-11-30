"""Approval requests bound to an exact action + parameters: single use, expiring, role-checked.

An approval for `publish_external {post: A}` cannot be reused for post B, by another agent, twice,
or after expiry. Owner-level approvals are accepted only from a configured owner channel.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from . import audit
from .db import iso, next_id, notify, tx, utcnow
from .errors import ApprovalError
from .registry import Registry


def params_hash(action: str, params: dict) -> str:
    canonical = json.dumps({"action": action, "params": params}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class Approvals:
    def __init__(self, conn, policy_raw: dict, registry: Registry):
        self.conn = conn
        self.r = registry
        cfg = policy_raw.get("approvals", {})
        self.ttl = timedelta(hours=cfg.get("default_ttl_hours", 24))
        self.owner_channels = set(cfg.get("owner_channels", ["local_cli"]))

    def request(self, requested_by: str, action: str, params: dict, required_level: str,
                reason: str = "", mission_id: str | None = None, estimate_cents: int = 0) -> str:
        if required_level not in ("coordinator", "owner"):
            raise ApprovalError(f"bad approval level {required_level}")
        now = utcnow()
        h = params_hash(action, params)
        with tx(self.conn):
            existing = self.conn.execute(
                "SELECT id FROM approvals WHERE requested_by=? AND params_hash=? AND status='pending' "
                "AND expires_at > ?", (requested_by, h, iso(now))).fetchone()
            if existing:
                return existing[0]     # identical pending request: no duplicate
            aid = next_id(self.conn, "A", now)
            self.conn.execute(
                "INSERT INTO approvals(id, requested_by, action, params_json, params_hash, reason, "
                "required_level, mission_id, estimate_cents, status, created_at, expires_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)",
                (aid, requested_by, action, json.dumps(params, sort_keys=True, default=str), h, reason,
                 required_level, mission_id, estimate_cents, iso(now), iso(now + self.ttl)))
            audience = "owner" if required_level == "owner" else f"{self.r.coordinator},owner"
            notify(self.conn, "info", audience,
                   f"Approval {aid} needed ({required_level}): {requested_by} wants '{action}' — {reason}")
        audit.log(self.conn, requested_by, "approval_requested", approval=aid, action=action,
                  level=required_level, estimate_cents=estimate_cents)
        return aid

    def get(self, aid: str) -> dict:
        row = self.conn.execute("SELECT * FROM approvals WHERE id = ?", (aid,)).fetchone()
        if not row:
            raise ApprovalError(f"unknown approval {aid}")
        return dict(row)

    def pending(self) -> list[dict]:
        self.expire()
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM approvals WHERE status='pending' ORDER BY created_at")]

    def expire(self) -> int:
        with tx(self.conn):
            cur = self.conn.execute(
                "UPDATE approvals SET status='expired' WHERE status IN ('pending','approved') "
                "AND expires_at <= ?", (iso(utcnow()),))
        return cur.rowcount

    def decide(self, aid: str, decided_by: str, approve: bool, channel: str, note: str = "") -> None:
        owner = self.r.owner
        with tx(self.conn):
            a = self.get(aid)
            if a["status"] != "pending":
                raise ApprovalError(f"{aid} is {a['status']}, not pending")
            if datetime.fromisoformat(a["expires_at"]) <= utcnow():
                self.conn.execute("UPDATE approvals SET status='expired' WHERE id=?", (aid,))
                raise ApprovalError(f"{aid} expired")
            if decided_by == a["requested_by"]:
                raise ApprovalError("an agent cannot approve its own request")
            if a["required_level"] == "owner" or decided_by == owner:
                if decided_by != owner:
                    raise ApprovalError(f"{aid} requires the owner's approval")
                if channel not in self.owner_channels:
                    raise ApprovalError(f"channel '{channel}' is not an authenticated owner channel")
            elif decided_by != self.r.coordinator:
                raise ApprovalError(f"{aid} requires the coordinator or the owner")
            self.conn.execute(
                "UPDATE approvals SET status=?, decided_by=?, decided_via=?, decision_note=?, decided_at=? "
                "WHERE id=?",
                ("approved" if approve else "denied", decided_by, channel, note, iso(utcnow()), aid))
        audit.log(self.conn, decided_by, "approval_decided", approval=aid,
                  decision="approved" if approve else "denied", channel=channel)

    def consume(self, aid: str, actor: str, action: str, params: dict) -> dict:
        """Atomically verify that an approval matches this exact request and mark it used."""
        h = params_hash(action, params)
        with tx(self.conn):
            a = self.get(aid)
            if a["status"] != "approved":
                raise ApprovalError(f"{aid} is {a['status']}, not approved")
            if datetime.fromisoformat(a["expires_at"]) <= utcnow():
                self.conn.execute("UPDATE approvals SET status='expired' WHERE id=?", (aid,))
                raise ApprovalError(f"{aid} expired")
            if a["requested_by"] != actor:
                raise ApprovalError(f"{aid} was requested by {a['requested_by']}, not {actor}")
            if a["action"] != action or a["params_hash"] != h:
                raise ApprovalError(f"{aid} does not match this action/parameters")
            cur = self.conn.execute(
                "UPDATE approvals SET status='consumed', consumed_at=? WHERE id=? AND status='approved'",
                (iso(utcnow()), aid))
            if cur.rowcount != 1:
                raise ApprovalError(f"{aid} already used")
        audit.log(self.conn, actor, "approval_consumed", approval=aid, action=action)
        return a
