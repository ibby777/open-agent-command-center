import json
from datetime import timedelta

from helpers import RuntimeCase

from oacc.db import iso, utcnow
from oacc.errors import DelegationError, MissionError
from oacc.orchestrator import Orchestrator, _parse_json
from oacc.providers import Completion


class MissionTests(RuntimeCase):
    def create(self, **kw):
        args = dict(objective="Do the thing", agent="analyst", created_by=self.owner, budget_cents=100)
        args.update(kw)
        return self.rt.missions.create(**args)

    def test_idempotent_creation(self):
        self.assertEqual(self.create(), self.create())

    def test_delegation_rules(self):
        parent = self.create(agent="research-lead")
        self.rt.missions.create(objective="sub", agent="analyst", created_by="research-lead", parent_id=parent)
        with self.assertRaisesRegex(DelegationError, "through the coordinator"):
            self.rt.missions.create(objective="sub", agent="engineering-lead", created_by="research-lead")
        with self.assertRaises(DelegationError):
            self.rt.missions.create(objective="sub", agent="developer", created_by="analyst")

    def test_depth_limit(self):
        parent = self.create(agent=self.coord)
        for _ in range(self.rt.missions.max_depth):
            parent = self.rt.missions.create(objective=f"level {parent}", agent=self.coord, created_by=self.coord,
                                             parent_id=parent)
        with self.assertRaisesRegex(DelegationError, "depth"):
            self.rt.missions.create(objective="too deep", agent=self.coord, created_by=self.coord, parent_id=parent)

    def test_loop_detection(self):
        a = self.create(agent="research-lead", objective="Same objective")
        b = self.rt.missions.create(objective="other", agent="analyst", created_by="research-lead", parent_id=a)
        with self.assertRaisesRegex(DelegationError, "loop"):
            self.rt.missions.create(objective="same   OBJECTIVE", agent="research-lead", created_by=self.coord,
                                    parent_id=b)

    def test_child_budget_must_fit_parent(self):
        parent = self.create(agent="research-lead", budget_cents=10)
        self.rt.missions.create(objective="a", agent="analyst", created_by="research-lead", parent_id=parent,
                                budget_cents=6)
        with self.assertRaisesRegex(DelegationError, "budget"):
            self.rt.missions.create(objective="b", agent="fact-checker", created_by="research-lead",
                                    parent_id=parent, budget_cents=6)

    def test_review_terms_block_until_owner_releases(self):
        mid = self.create(objective="Send a wire transfer to the supplier")
        self.assertEqual(self.rt.missions.get(mid)["status"], "blocked")
        with self.assertRaises(MissionError):
            self.rt.missions.set_status(mid, "queued", self.coord)
        self.rt.missions.set_status(mid, "queued", self.owner)

    def test_lease_is_exclusive_and_recovered(self):
        mid = self.create()
        m = self.rt.missions.claim("analyst", "w1")
        self.assertEqual(m["id"], mid)
        self.assertIsNone(self.rt.missions.claim("analyst", "w2"))
        self.rt.conn.execute("UPDATE missions SET lease_expires=? WHERE id=?",
                             (iso(utcnow() - timedelta(seconds=5)), mid))
        self.assertEqual(self.rt.missions.recover_expired(), [mid])
        self.assertEqual(self.rt.missions.get(mid)["status"], "queued")

    def test_retries_then_fail(self):
        mid = self.create(max_attempts=2)
        for _ in range(2):
            self.rt.conn.execute("UPDATE missions SET not_before=NULL WHERE id=?", (mid,))
            self.rt.missions.claim("analyst", "w")
            status = self.rt.missions.fail(mid, "w", "boom")
        self.assertEqual(status, "failed")

    def test_dependencies_respected(self):
        first = self.create(objective="first")
        self.create(objective="second", dependencies=[first], agent="analyst")
        self.assertEqual(self.rt.missions.claim("analyst", "w")["id"], first)
        self.assertIsNone(self.rt.missions.claim("analyst", "w"))

    def test_no_self_review(self):
        mid = self.create()
        self.rt.missions.claim("analyst", "w")
        self.rt.missions.submit(mid, "w", [], [])
        with self.assertRaisesRegex(MissionError, "own mission"):
            self.rt.missions.review(mid, "analyst", True, "")
        with self.assertRaisesRegex(MissionError, "may not review"):
            self.rt.missions.review(mid, "writer", True, "")
        self.rt.missions.review(mid, "research-lead", True, "ok")
        self.assertEqual(self.rt.missions.get(mid)["status"], "completed")

    def test_paused_department_not_claimed(self):
        self.create()
        self.rt.killswitch.pause(self.owner, "x", department="research")
        self.assertIsNone(self.rt.missions.claim("analyst", "w"))


class OrchestratorTests(RuntimeCase):
    def run_all(self):
        return Orchestrator(self.rt, log=lambda *a: None).run()

    def test_end_to_end_offline(self):
        mid = self.rt.missions.create(objective="Research the market and write a blog post", agent=self.coord,
                                      created_by=self.owner, budget_cents=100)
        self.run_all()
        missions = self.rt.missions.list()
        self.assertEqual(self.rt.missions.get(mid)["status"], "review")     # waits for the owner
        self.assertTrue(all(m["status"] == "completed" for m in missions if m["id"] != mid))
        agents = {m["agent"] for m in missions}
        self.assertTrue({"research-lead", "content-lead", "analyst", "writer"} <= agents)
        out = self.ws.home / json.loads(self.rt.missions.get(mid)["deliverables"])[-1]
        self.assertIn("Summary", out.read_text())
        note = self.rt.conn.execute("SELECT message FROM notifications WHERE message LIKE '%ready for your review%'")
        self.assertEqual(len(note.fetchall()), 1)
        self.rt.missions.review(mid, self.owner, True, "ok")
        self.assertEqual(self.rt.missions.get(mid)["status"], "completed")

    def test_usage_recorded_and_audit_intact(self):
        from oacc import audit
        self.rt.missions.create(objective="Find competitors", agent="research-lead", created_by=self.owner,
                                budget_cents=50)
        self.run_all()
        n = self.rt.conn.execute("SELECT COUNT(*) FROM model_usage").fetchone()[0]
        self.assertGreater(n, 3)
        self.assertTrue(audit.verify(self.rt.conn)[0])

    def test_halted_org_does_nothing(self):
        self.rt.missions.create(objective="x", agent="analyst", created_by=self.owner)
        self.rt.killswitch.pause(self.owner, "x")
        self.assertEqual(self.run_all(), 0)
        self.assertEqual(self.rt.missions.list()[0]["status"], "queued")

    def test_budget_exhaustion_fails_mission_without_retry(self):
        path = self.ws.home / "config/models.toml"
        path.write_text(path.read_text().replace("usd_per_mtok = 0.0", "usd_per_mtok = 1000.0"))
        self.reopen().pin()
        mid = self.rt.missions.create(objective="x", agent="analyst", created_by=self.owner, budget_cents=1)
        self.run_all()
        m = self.rt.missions.get(mid)
        self.assertEqual(m["status"], "failed")
        self.assertIn("budget", m["last_error"])

    def test_invalid_plan_falls_back_to_direct_work(self):
        orch = Orchestrator(self.rt, log=lambda *a: None)
        orch.call_model = lambda *a, **k: Completion('{"subtasks": [{"agent": "intruder", "objective": "x"}]}',
                                                     1, 1, 0.0, "fake")
        mid = self.rt.missions.create(objective="x", agent="research-lead", created_by=self.owner)
        m = self.rt.missions.claim("research-lead", orch.worker_id)
        self.assertFalse(orch._plan(m))
        self.assertEqual([c for c in self.rt.missions.list() if c["parent_id"] == mid], [])

    def test_rejected_review_requeues(self):
        orch = Orchestrator(self.rt, log=lambda *a: None)
        mid = self.rt.missions.create(objective="x", agent="analyst", created_by=self.owner)
        self.rt.missions.claim("analyst", orch.worker_id)
        self.rt.missions.submit(mid, orch.worker_id, [], [])
        orch.call_model = lambda *a, **k: Completion('{"accept": false, "notes": "needs sources"}', 1, 1, 0.0, "f")
        orch.process_review(self.rt.missions.claim_review(orch.worker_id))
        m = self.rt.missions.get(mid)
        self.assertEqual((m["status"], m["quality_review"]), ("queued", "needs sources"))

    def test_deliverables_readable_and_confined(self):
        orch = Orchestrator(self.rt, log=lambda *a: None)
        mid = self.rt.missions.create(objective="x", agent="analyst", created_by=self.owner)
        self.run_all()
        m = self.rt.missions.get(mid)
        self.assertIn("deliverable", orch._read_deliverable(m))
        outside = dict(m, deliverables=json.dumps(["../../etc/passwd"]))
        self.assertEqual(orch._read_deliverable(outside), "")

    def test_parse_json(self):
        self.assertEqual(_parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertIsNone(_parse_json("no json"))
        self.assertIsNone(_parse_json("{broken"))
