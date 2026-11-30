import threading

from helpers import RuntimeCase, noop

from oacc import audit
from oacc.errors import BudgetExceeded, BudgetSuspended, ConfigError
from oacc.guard import CostEstimate
from oacc.ledger import Ledger, usd_to_cents


class LedgerTests(RuntimeCase):
    def reserve(self, cents, category="ai_api", essential=False, mission_id=None):
        return self.rt.ledger.reserve(category=category, estimate_cents=cents, agent="analyst",
                                      department="research", mission_id=mission_id, essential=essential)

    def test_round_up(self):
        self.assertEqual(usd_to_cents(0.0001, 1.0), 1)
        self.assertEqual(usd_to_cents(0.0, 1.0), 0)

    def test_settle_keeps_fractions_and_rounds_up_totals(self):
        rid = self.reserve(5)
        self.rt.ledger.settle(rid, 0.25)
        rid = self.reserve(5)
        self.rt.ledger.settle(rid, 0.25)
        self.assertEqual(self.rt.ledger.committed(self.rt.ledger.report()["period"], "ai_api"), 1)

    def test_suspend_nonessential_then_hard_stop(self):
        self.reserve(2300)                       # cap 3000: 76.7 %
        with self.assertRaises(BudgetSuspended):
            self.reserve(200)                    # 83 % > 80 % suspend
        self.reserve(500, essential=True)        # 93 % < 95 % hard stop
        with self.assertRaisesRegex(BudgetExceeded, "hard stop"):
            self.reserve(100, essential=True)

    def test_release_frees_budget(self):
        rid = self.reserve(2300)
        self.rt.ledger.release(rid)
        self.reserve(2300)

    def test_guard_settles_estimate_when_no_cost_reported(self):
        self.rt.guard.execute("analyst", "research", {}, noop, estimate=CostEstimate("tools", 7))
        self.assertEqual(self.rt.ledger.report()["categories"]["tools"]["committed"], 7)

    def test_guard_settles_reported_cost(self):
        def fn(ctx):
            ctx.report_cost(2)
        self.rt.guard.execute("analyst", "research", {}, fn, estimate=CostEstimate("tools", 7))
        self.assertEqual(self.rt.ledger.report()["categories"]["tools"]["committed"], 2)

    def test_concurrent_reservations_cannot_overshoot(self):
        errors, ok = [], []

        def worker():
            try:
                ok.append(self.reserve(500, essential=True))
            except BudgetExceeded as exc:
                errors.append(exc)
        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(ok), 5)            # 5 * 500 = 2500 <= 95 % of 3000; a 6th would exceed it
        self.assertLessEqual(self.rt.ledger.committed(self.rt.ledger.report()["period"], "ai_api"), 2850)

    def test_mission_budget_enforced(self):
        mid = self.rt.missions.create(objective="x", agent="analyst", created_by=self.owner, budget_cents=10)
        self.reserve(8, mission_id=mid)
        with self.assertRaisesRegex(BudgetExceeded, "mission"):
            self.reserve(3, mission_id=mid)

    def test_alerts_once_per_threshold(self):
        self.reserve(1600, essential=True)
        self.reserve(10, essential=True)
        rows = self.rt.conn.execute("SELECT message FROM notifications WHERE message LIKE 'Budget ai_api%'").fetchall()
        self.assertEqual(len(rows), 1)

    def test_external_charge_roles(self):
        with self.assertRaises(BudgetExceeded):
            self.rt.ledger.record_external_charge(recorded_by="writer", category="tools", cents=1, description="x")
        self.rt.ledger.record_external_charge(recorded_by=self.owner, category="tools", cents=100, description="x")

    def test_category_caps_cannot_exceed_total(self):
        with self.assertRaises(ConfigError):
            Ledger(self.rt.conn, {"monthly_cap_cents": 10, "categories": {"a": {"cap_cents": 20}}},
                   self.rt.registry)


class AuditTests(RuntimeCase):
    def test_chain_detects_modification_and_deletion(self):
        for i in range(5):
            audit.log(self.rt.conn, "analyst", "test", i=i)
        self.assertTrue(audit.verify(self.rt.conn)[0])
        self.rt.conn.execute("UPDATE audit SET details='{}' WHERE id=2")
        self.assertFalse(audit.verify(self.rt.conn)[0])

    def test_deletion_detected(self):
        for i in range(5):
            audit.log(self.rt.conn, "analyst", "test", i=i)
        self.rt.conn.execute("DELETE FROM audit WHERE id=3")
        ok, msg = audit.verify(self.rt.conn)
        self.assertFalse(ok)
        self.assertIn("gap", msg)

    def test_secrets_redacted_in_audit(self):
        audit.log(self.rt.conn, "analyst", "test", note="token: " + "ghp_" + "a" * 30)
        details = audit.recent(self.rt.conn, 1)[0]["details"]
        self.assertNotIn("ghp_aaaa", details)
        self.assertIn("REDACTED", details)
