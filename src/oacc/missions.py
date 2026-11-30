"""Missions: persistence, delegation, leasing, retries, crash recovery and independent review.

Guarantees:
- No duplicate execution: a mission is claimed by one worker at a time through an atomic lease, and
  duplicate creation is prevented by a unique idempotency key.
- No delegation loops: depth limit, children limit, and refusal to re-delegate the same objective to
  an agent already in the ancestor chain. Sub-mission budgets must fit in what the parent has left.
- Crash recovery: expired leases are re-queued (counting as a failed attempt).
- Independent review: the agent that did the work cannot accept its own deliverable.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from . import audit
from .db import iso, next_id, notify, tx, utcnow
from .errors import DelegationError, MissionError
from .killswitch import KillSwitch
from .policy import Policy
from .registry import Registry

TERMINAL = {"completed", "failed", "cancelled"}


def _norm_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.lower().split()).encode()).hexdigest()


class Missions:
    def __init__(self, conn, registry: Registry, policy: Policy, killswitch: KillSwitch):
        self.conn, self.r, self.p, self.ks = conn, registry, policy, killswitch
        d = policy.delegation
        self.max_depth = int(d.get("max_depth", 3))
        self.max_children = int(d.get("max_children_per_mission", 10))
        self.default_attempts = int(d.get("max_attempts_default", 3))
        self.backoff = int(d.get("retry_backoff_seconds", 30))
        self.lease_s = int(d.get("lease_seconds", 900))
        self.review_terms = [t.lower() for t in policy.missions.get("review_terms", [])]

    def screen(self, objective: str) -> list[str]:
        low = objective.lower()
        return [t for t in self.review_terms if t in low]

    # ---------- creation ----------
    def create(self, *, objective: str, agent: str, created_by: str, priority: int = 3,
               budget_cents: int = 0, dependencies: list[str] | None = None, parent_id: str | None = None,
               essential: bool = False, max_attempts: int | None = None,
               idempotency_key: str | None = None) -> str:
        objective = (objective or "").strip()
        if not objective:
            raise MissionError("objective required")
        if not 1 <= priority <= 4:
            raise MissionError("priority must be 1 (critical) .. 4 (low)")
        if budget_cents < 0:
            raise MissionError("budget cannot be negative")
        assignee = self.r.get(agent)
        dependencies = list(dependencies or [])
        ok, why = self.p.may_delegate(created_by, agent)
        if not ok:
            raise DelegationError(why)
        ohash = _norm_hash(objective)
        key = idempotency_key or hashlib.sha256(f"{created_by}|{agent}|{parent_id}|{ohash}".encode()).hexdigest()
        flags = self.screen(objective)

        with tx(self.conn):
            dup = self.conn.execute("SELECT id FROM missions WHERE idempotency_key=?", (key,)).fetchone()
            if dup:
                return dup[0]
            depth, root_id = 0, None
            if parent_id:
                parent = self._get(parent_id)
                if parent["status"] in TERMINAL:
                    raise DelegationError(f"parent {parent_id} is {parent['status']}")
                depth = parent["depth"] + 1
                root_id = parent["root_id"] or parent["id"]
                if depth > self.max_depth:
                    raise DelegationError(f"delegation depth {depth} exceeds limit {self.max_depth}")
                n = self.conn.execute("SELECT COUNT(*) FROM missions WHERE parent_id=?", (parent_id,)).fetchone()[0]
                if n >= self.max_children:
                    raise DelegationError(f"{parent_id} already has {n} sub-missions (limit {self.max_children})")
                for anc in self._ancestors(parent_id):
                    if anc["agent"] == agent and anc["objective_hash"] == ohash:
                        raise DelegationError(f"delegation loop: {agent} already owns this objective in {anc['id']}")
                allocated = self.conn.execute(
                    "SELECT COALESCE(SUM(budget_cents),0) FROM missions WHERE parent_id=? AND status != 'cancelled'",
                    (parent_id,)).fetchone()[0]
                own_spend = self.conn.execute(
                    "SELECT COALESCE(SUM(CASE WHEN status='settled' THEN COALESCE(actual_exact_cents, actual_cents) "
                    "WHEN status='open' THEN estimate_cents ELSE 0 END),0) FROM reservations WHERE mission_id=?",
                    (parent_id,)).fetchone()[0]
                available = parent["budget_cents"] - allocated - own_spend
                if budget_cents > available:
                    raise DelegationError(f"sub-mission budget {budget_cents} exceeds what {parent_id} has left "
                                          f"({max(available, 0)})")
            for dep in dependencies:
                self._get(dep)   # must already exist -> the dependency graph is acyclic by construction
            mid = next_id(self.conn, "M")
            status = "blocked" if flags else "queued"
            now = iso(utcnow())
            self.conn.execute(
                "INSERT INTO missions(id, objective, objective_hash, department, agent, priority, budget_cents, "
                "status, dependencies, parent_id, root_id, depth, created_by, idempotency_key, essential, "
                "max_attempts, review_flags, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, objective, ohash, assignee.department, agent, priority, budget_cents, status,
                 json.dumps(dependencies), parent_id, root_id, depth, created_by, key, int(essential),
                 max_attempts or self.default_attempts, ",".join(flags) or None, now, now))
            if flags:
                notify(self.conn, "warning", "owner",
                       f"Mission {mid} blocked for owner review ({', '.join(flags)}): {objective[:120]}")
        audit.log(self.conn, created_by, "mission_created", mission=mid, agent=agent, parent=parent_id,
                  depth=depth, budget_cents=budget_cents, review_flags=flags)
        return mid

    # ---------- execution lifecycle ----------
    def claim(self, agent: str, worker_id: str) -> dict | None:
        """Atomically lease the highest-priority runnable mission for this agent."""
        if not self.ks.is_running(self.r.get(agent).department):
            return None
        now = utcnow()
        claimed = None
        with tx(self.conn):
            rows = self.conn.execute(
                "SELECT * FROM missions WHERE agent=? AND status='queued' "
                "AND (not_before IS NULL OR not_before <= ?) ORDER BY priority, created_at",
                (agent, iso(now))).fetchall()
            for m in rows:
                deps = json.loads(m["dependencies"])
                if deps:
                    ok_states = ("'completed','failed','cancelled'" if m["stage"] == "synthesize" else "'completed'")
                    done = self.conn.execute(
                        f"SELECT COUNT(*) FROM missions WHERE id IN ({','.join('?' * len(deps))}) "
                        f"AND status IN ({ok_states})", deps).fetchone()[0]
                    if done != len(deps):
                        continue
                cur = self.conn.execute(
                    "UPDATE missions SET status='running', lease_owner=?, lease_expires=?, attempts=attempts+1, "
                    "updated_at=? WHERE id=? AND status='queued'",
                    (worker_id, iso(now + timedelta(seconds=self.lease_s)), iso(now), m["id"]))
                if cur.rowcount == 1:
                    claimed = self._get(m["id"])
                    break
        if claimed:
            audit.log(self.conn, agent, "mission_claimed", mission=claimed["id"], worker=worker_id,
                      attempt=claimed["attempts"])
        return claimed

    def heartbeat(self, mission_id: str, worker_id: str) -> None:
        with tx(self.conn):
            self._owned(mission_id, worker_id)
            self.conn.execute("UPDATE missions SET lease_expires=? WHERE id=?",
                              (iso(utcnow() + timedelta(seconds=self.lease_s)), mission_id))

    def submit(self, mission_id: str, worker_id: str, deliverables: list, evidence: list) -> None:
        """Work done -> waits for an independent review."""
        with tx(self.conn):
            m = self._owned(mission_id, worker_id)
            self.conn.execute(
                "UPDATE missions SET status='review', deliverables=?, evidence=?, lease_owner=NULL, "
                "lease_expires=NULL, updated_at=? WHERE id=?",
                (json.dumps(deliverables), json.dumps(evidence), iso(utcnow()), mission_id))
        audit.log(self.conn, m["agent"], "mission_submitted", mission=mission_id)

    def reviewer_for(self, m: dict) -> str:
        """Specialists are reviewed by their head, heads by the coordinator, and the coordinator's
        top-level missions by the owner."""
        r = self.r
        agent = r.get(m["agent"])
        if not agent.is_head:
            return r.head_of(agent.department)
        if agent.id != r.coordinator:
            return r.coordinator
        return r.owner

    def review(self, mission_id: str, reviewer: str, accept: bool, notes: str) -> None:
        with tx(self.conn):
            m = self._get(mission_id)
            if m["status"] not in ("review", "reviewing"):
                raise MissionError(f"{mission_id} is {m['status']}, not in review")
            if reviewer == m["agent"]:
                raise MissionError("an agent cannot review its own mission")
            allowed = {self.r.owner, self.r.coordinator, self.r.head_of(m["department"])}
            if reviewer not in allowed:
                raise MissionError(f"{reviewer} may not review {mission_id}")
            status = "completed" if accept else "queued"
            self.conn.execute(
                "UPDATE missions SET status=?, quality_review=?, lease_owner=NULL, lease_expires=NULL, "
                "updated_at=? WHERE id=?", (status, notes, iso(utcnow()), mission_id))
            if not accept and m["attempts"] >= m["max_attempts"]:
                self.conn.execute("UPDATE missions SET status='failed', last_error=? WHERE id=?",
                                  (f"rejected in review: {notes}"[:2000], mission_id))
        audit.log(self.conn, reviewer, "mission_reviewed", mission=mission_id, accepted=accept)

    def fail(self, mission_id: str, worker_id: str, error: str, final: bool = False) -> str:
        """Record a failed attempt. final=True skips retries (e.g. no budget left)."""
        with tx(self.conn):
            m = self._owned(mission_id, worker_id)
            if final:
                m = dict(m, attempts=m["max_attempts"])
            status = self._fail_locked(m, error)
        audit.log(self.conn, m["agent"], "mission_failed_attempt", mission=mission_id, attempt=m["attempts"],
                  error=error[:500], new_status=status)
        return status

    def _fail_locked(self, m, error: str) -> str:
        now = utcnow()
        if m["attempts"] >= m["max_attempts"]:
            status, not_before = "failed", None
            notify(self.conn, "warning", self.r.coordinator,
                   f"Mission {m['id']} failed after {m['attempts']} attempts: {error[:200]}")
        else:
            status = "queued"
            not_before = iso(now + timedelta(seconds=self.backoff * (2 ** max(m["attempts"] - 1, 0))))
        self.conn.execute(
            "UPDATE missions SET status=?, last_error=?, not_before=?, lease_owner=NULL, lease_expires=NULL, "
            "updated_at=? WHERE id=?", (status, error[:2000], not_before, iso(now), m["id"]))
        return status

    def recover_expired(self) -> list[str]:
        """Re-queue missions whose worker died (lease expired). Run on startup and periodically."""
        recovered = []
        with tx(self.conn):
            for m in self.conn.execute("SELECT * FROM missions WHERE status='running' AND lease_expires < ?",
                                       (iso(utcnow()),)).fetchall():
                self._fail_locked(m, "lease expired (worker crashed or exceeded runtime)")
                recovered.append(m["id"])
            self.conn.execute("UPDATE missions SET status='review', lease_owner=NULL, lease_expires=NULL "
                              "WHERE status='reviewing' AND lease_expires < ?", (iso(utcnow()),))
        for mid in recovered:
            audit.log(self.conn, "system", "mission_recovered", mission=mid)
        return recovered

    def delegated(self, mission_id: str, worker_id: str, child_ids: list[str], plan_path: str) -> None:
        """The mission handed work to sub-missions: wait for them, then synthesize (one round)."""
        with tx(self.conn):
            m = self._owned(mission_id, worker_id)
            deps = list(dict.fromkeys(json.loads(m["dependencies"]) + child_ids))
            self.conn.execute(
                "UPDATE missions SET status='queued', stage='synthesize', dependencies=?, deliverables=?, "
                "attempts=MAX(attempts-1, 0), lease_owner=NULL, lease_expires=NULL, updated_at=? WHERE id=?",
                (json.dumps(deps), json.dumps([plan_path]), iso(utcnow()), mission_id))
        audit.log(self.conn, m["agent"], "mission_delegated", mission=mission_id, children=child_ids)

    def release(self, mission_id: str, worker_id: str, reason: str, delay_s: int = 0) -> None:
        """Give a claimed mission back without counting an attempt (e.g. halted, approval pending)."""
        with tx(self.conn):
            self._owned(mission_id, worker_id)
            nb = iso(utcnow() + timedelta(seconds=delay_s)) if delay_s else None
            self.conn.execute(
                "UPDATE missions SET status='queued', attempts=MAX(attempts-1, 0), lease_owner=NULL, "
                "lease_expires=NULL, last_error=?, not_before=?, updated_at=? WHERE id=?",
                (reason[:500], nb, iso(utcnow()), mission_id))

    def claim_review(self, worker_id: str) -> dict | None:
        """Lease the next mission waiting for an agent reviewer (owner reviews are skipped)."""
        now = utcnow()
        with tx(self.conn):
            for m in self.conn.execute("SELECT * FROM missions WHERE status='review' ORDER BY priority, updated_at"):
                if self.reviewer_for(dict(m)) == self.r.owner or not self.ks.is_running(m["department"]):
                    continue
                cur = self.conn.execute(
                    "UPDATE missions SET status='reviewing', lease_owner=?, lease_expires=? WHERE id=? "
                    "AND status='review'", (worker_id, iso(now + timedelta(seconds=self.lease_s)), m["id"]))
                if cur.rowcount == 1:
                    return self._get(m["id"])
        return None

    def unclaim_review(self, mission_id: str, worker_id: str) -> None:
        with tx(self.conn):
            self.conn.execute("UPDATE missions SET status='review', lease_owner=NULL, lease_expires=NULL "
                              "WHERE id=? AND status='reviewing' AND lease_owner=?", (mission_id, worker_id))

    # ---------- management ----------
    def set_status(self, mission_id: str, status: str, by: str, note: str = "") -> None:
        allowed_by = {s: {self.r.owner, self.r.coordinator} for s in ("cancelled", "paused", "queued")}
        if status not in allowed_by:
            raise MissionError(f"cannot set status {status} directly")
        if by not in allowed_by[status]:
            raise MissionError(f"{by} may not set {status}")
        with tx(self.conn):
            m = self._get(mission_id)
            if m["status"] in TERMINAL:
                raise MissionError(f"{mission_id} is already {m['status']}")
            if m["status"] == "blocked" and m["review_flags"] and by != self.r.owner:
                raise MissionError("flagged missions can only be released by the owner")
            self.conn.execute(
                "UPDATE missions SET status=?, lease_owner=NULL, lease_expires=NULL, updated_at=?, "
                "last_error=COALESCE(?, last_error) WHERE id=?", (status, iso(utcnow()), note or None, mission_id))
        audit.log(self.conn, by, "mission_status", mission=mission_id, status=status, note=note)

    def get(self, mission_id: str) -> dict:
        return self._get(mission_id)

    def list(self, status: str | None = None, agent: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM missions WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if agent:
            q += " AND agent=?"
            args.append(agent)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY created_at, id", args)]

    def counts(self) -> dict:
        return {r[0]: r[1] for r in self.conn.execute("SELECT status, COUNT(*) FROM missions GROUP BY status")}

    # ---------- helpers ----------
    def _get(self, mission_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM missions WHERE id=?", (mission_id,)).fetchone()
        if not row:
            raise MissionError(f"unknown mission {mission_id}")
        return dict(row)

    def _owned(self, mission_id: str, worker_id: str) -> dict:
        m = self._get(mission_id)
        if m["status"] != "running" or m["lease_owner"] != worker_id:
            raise MissionError(f"{mission_id} is not leased to {worker_id}")
        if datetime.fromisoformat(m["lease_expires"]) < utcnow():
            raise MissionError(f"lease on {mission_id} expired")
        return m

    def _ancestors(self, mission_id: str) -> list[dict]:
        out, cur, seen = [], mission_id, set()
        while cur and cur not in seen:
            seen.add(cur)
            m = self._get(cur)
            out.append(m)
            cur = m["parent_id"]
        return out
