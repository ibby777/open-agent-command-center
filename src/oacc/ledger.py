"""Central cost ledger: estimate -> reserve -> settle.

"Committed" spend = settled actual costs + open reservations. Limits are checked against committed
spend, so concurrent jobs cannot jointly overshoot a cap and delayed provider billing is covered.
All amounts are integer minor units ("cents") of the configured currency; settled costs may keep
fractions of a cent and are rounded up when totalled.
"""
from __future__ import annotations

import math

from . import audit
from .db import iso, notify, tx, utcnow
from .errors import BudgetExceeded, BudgetSuspended, ConfigError, MissionError
from .registry import Registry


def period_of(dt=None) -> str:
    return (dt or utcnow()).strftime("%Y-%m")


def usd_to_cents(usd: float, rate: float) -> int:
    """Round UP: estimates must never understate cost."""
    return int(math.ceil(usd * rate * 100 - 1e-9))


class Ledger:
    _COMMITTED = ("COALESCE(SUM(CASE WHEN status='settled' THEN COALESCE(actual_exact_cents, actual_cents) "
                  "WHEN status='open' THEN estimate_cents ELSE 0 END),0)")

    def __init__(self, conn, budget: dict, registry: Registry):
        self.conn = conn
        self.r = registry
        self.currency = budget.get("currency", "USD")
        self.usd_rate = float(budget.get("usd_rate", 1.0))
        self.cats = budget.get("categories", {})
        self.total_cap = int(budget["monthly_cap_cents"])
        self.thresholds = sorted(budget.get("alert_thresholds", [0.5, 0.75, 0.9]))
        self.suspend_at = float(budget.get("suspend_nonessential_at", 0.8))
        self.hard_stop = float(budget.get("hard_stop_at", 0.95))
        if sum(int(c["cap_cents"]) for c in self.cats.values()) > self.total_cap:
            raise ConfigError("category caps exceed the monthly cap")
        if not 0 < self.suspend_at <= self.hard_stop <= 1:
            raise ConfigError("need 0 < suspend_nonessential_at <= hard_stop_at <= 1")

    def fmt(self, cents: float) -> str:
        return f"{cents / 100:.2f} {self.currency}"

    # ---------- queries ----------
    def committed(self, period: str, category: str | None = None) -> int:
        q = f"SELECT {self._COMMITTED} FROM reservations WHERE period = ?"
        args = [period]
        if category:
            q += " AND category = ?"
            args.append(category)
        return int(math.ceil(self.conn.execute(q, args).fetchone()[0] - 1e-9))

    def mission_committed(self, mission_id: str) -> int:
        return int(math.ceil(self.conn.execute(
            f"SELECT {self._COMMITTED} FROM reservations WHERE mission_id = ?", (mission_id,)).fetchone()[0] - 1e-9))

    def mission_actual(self, mission_id: str) -> int:
        return int(math.ceil(self.conn.execute(
            "SELECT COALESCE(SUM(COALESCE(actual_exact_cents, actual_cents)),0) FROM reservations "
            "WHERE mission_id = ? AND status='settled'", (mission_id,)).fetchone()[0] - 1e-9))

    # ---------- commands ----------
    def reserve(self, *, category: str, estimate_cents: int, agent: str, department: str | None,
                mission_id: str | None, essential: bool = False, description: str = "",
                owner_unlocked: bool = False) -> int:
        if category not in self.cats:
            raise BudgetExceeded(f"unknown budget category '{category}'")
        if estimate_cents < 0:
            raise BudgetExceeded("negative estimate")
        if self.cats[category].get("requires_owner_unlock") and not owner_unlocked:
            raise BudgetExceeded(f"category '{category}' requires the owner's approval (use_emergency_reserve)")
        period = period_of()
        with tx(self.conn):
            for scope, cap in ((category, int(self.cats[category]["cap_cents"])), (None, self.total_cap)):
                after = self.committed(period, scope) + estimate_cents
                label = scope or "total"
                if after > cap * self.hard_stop:
                    raise BudgetExceeded(f"{label}: {self.fmt(after)} would exceed the hard stop "
                                         f"({self.hard_stop:.0%} of {self.fmt(cap)})")
                if not essential and after > cap * self.suspend_at:
                    raise BudgetSuspended(f"{label}: non-essential billable work is suspended above "
                                          f"{self.suspend_at:.0%} of {self.fmt(cap)}")
            if mission_id:
                row = self.conn.execute("SELECT budget_cents FROM missions WHERE id=?", (mission_id,)).fetchone()
                if not row:
                    raise MissionError(f"unknown mission {mission_id}")
                children = self.conn.execute(
                    "SELECT COALESCE(SUM(budget_cents),0) FROM missions WHERE parent_id=? AND status != 'cancelled'",
                    (mission_id,)).fetchone()[0]
                if self.mission_committed(mission_id) + children + estimate_cents > row[0]:
                    raise BudgetExceeded(f"mission {mission_id} budget {self.fmt(row[0])} would be exceeded "
                                         f"(incl. {self.fmt(children)} allocated to sub-missions)")
            cur = self.conn.execute(
                "INSERT INTO reservations(period, category, department, agent, mission_id, description, "
                "estimate_cents, status, essential, created_at) VALUES (?,?,?,?,?,?,?,'open',?,?)",
                (period, category, department, agent, mission_id, description, estimate_cents,
                 int(essential), iso(utcnow())))
            rid = cur.lastrowid
            self._check_alerts(period)
        return rid

    def settle(self, reservation_id: int, actual_cents: float) -> None:
        if actual_cents < 0:
            raise BudgetExceeded("negative actual cost")
        exact = float(actual_cents)
        whole = int(math.ceil(exact - 1e-9))
        with tx(self.conn):
            row = self.conn.execute("SELECT * FROM reservations WHERE id=?", (reservation_id,)).fetchone()
            if not row or row["status"] != "open":
                raise BudgetExceeded(f"reservation {reservation_id} not open")
            self.conn.execute(
                "UPDATE reservations SET status='settled', actual_cents=?, actual_exact_cents=?, settled_at=? "
                "WHERE id=?", (whole, exact, iso(utcnow()), reservation_id))
            if row["mission_id"]:
                self.conn.execute("UPDATE missions SET actual_cents=?, updated_at=? WHERE id=?",
                                  (self.mission_actual(row["mission_id"]), iso(utcnow()), row["mission_id"]))
            if exact > row["estimate_cents"]:
                notify(self.conn, "warning", self.r.coordinator,
                       f"Cost overrun: reservation {reservation_id} estimated {self.fmt(row['estimate_cents'])}, "
                       f"actual {self.fmt(exact)}")
            self._check_alerts(row["period"])

    def release(self, reservation_id: int) -> None:
        """Cancel an open reservation when the action never ran."""
        with tx(self.conn):
            cur = self.conn.execute(
                "UPDATE reservations SET status='released', actual_cents=0, settled_at=? WHERE id=? AND status='open'",
                (iso(utcnow()), reservation_id))
            if cur.rowcount != 1:
                raise BudgetExceeded(f"reservation {reservation_id} not open")

    def record_external_charge(self, *, recorded_by: str, category: str, cents: int, description: str) -> int:
        """Bills paid outside the runtime (hosting, subscriptions). Recorded by the owner or the
        coordinator; not blocked by caps because the money is already spent, but alerts still fire."""
        if recorded_by not in (self.r.owner, self.r.coordinator):
            raise BudgetExceeded("only the owner or the coordinator can record external charges")
        if category not in self.cats:
            raise BudgetExceeded(f"unknown budget category '{category}'")
        if cents < 0:
            raise BudgetExceeded("negative charge")
        period = period_of()
        with tx(self.conn):
            cur = self.conn.execute(
                "INSERT INTO reservations(period, category, agent, description, estimate_cents, actual_cents, "
                "actual_exact_cents, status, essential, created_at, settled_at) "
                "VALUES (?,?,?,?,?,?,?,'settled',1,?,?)",
                (period, category, recorded_by, description, cents, cents, float(cents), iso(utcnow()),
                 iso(utcnow())))
            self._check_alerts(period)
        audit.log(self.conn, recorded_by, "external_charge", category=category, cents=cents, description=description)
        return cur.lastrowid

    def _check_alerts(self, period: str) -> None:
        scopes = [(c, int(v["cap_cents"])) for c, v in self.cats.items()] + [("total", self.total_cap)]
        for scope, cap in scopes:
            if cap <= 0:
                continue
            ratio = self.committed(period, None if scope == "total" else scope) / cap
            for t in self.thresholds:
                if ratio >= t:
                    cur = self.conn.execute(
                        "INSERT OR IGNORE INTO alerts_sent(period, scope, threshold) VALUES (?,?,?)",
                        (period, scope, t))
                    if cur.rowcount:
                        notify(self.conn, "critical" if t >= 0.9 else "warning", f"owner,{self.r.coordinator}",
                               f"Budget {scope} reached {t:.0%} for {period}: "
                               f"{self.fmt(ratio * cap)} of {self.fmt(cap)} committed")

    # ---------- reporting ----------
    def report(self, period: str | None = None) -> dict:
        period = period or period_of()

        def group(col):
            rows = self.conn.execute(
                f"SELECT COALESCE({col}, '-') k, SUM(estimate_cents) est, "
                "SUM(CASE WHEN status='settled' THEN COALESCE(actual_exact_cents, actual_cents) ELSE 0 END) act, "
                "SUM(CASE WHEN status='open' THEN estimate_cents ELSE 0 END) open_ "
                f"FROM reservations WHERE period=? GROUP BY {col} ORDER BY k", (period,)).fetchall()
            return {r["k"]: {"estimated": r["est"], "actual": r["act"], "open": r["open_"]} for r in rows}

        return {
            "period": period,
            "currency": self.currency,
            "total_cap": self.total_cap,
            "total_committed": self.committed(period),
            "categories": {c: {"cap": int(v["cap_cents"]), "committed": self.committed(period, c)}
                           for c, v in self.cats.items()},
            "by_department": group("department"),
            "by_agent": group("agent"),
            "by_mission": group("mission_id"),
        }
