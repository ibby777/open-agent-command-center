import time

from helpers import RuntimeCase, noop

from oacc import audit
from oacc.errors import (ApprovalError, ApprovalRequired, BudgetExceeded, ExecutionTimeout, Halted, IntegrityError,
                         PolicyDenied)
from oacc.guard import ActionContext, CostEstimate, guarded_tool
from oacc.ledger import period_of


class PolicyTests(RuntimeCase):
    def test_autonomous_action_allowed(self):
        self.assertEqual(self.rt.guard.execute("analyst", "research", {}, noop), "ok")

    def test_unknown_action_denied_by_default(self):
        with self.assertRaisesRegex(PolicyDenied, "default deny"):
            self.rt.guard.execute("analyst", "launch_rocket", {}, noop)

    def test_forbidden_action_denied_even_for_coordinator(self):
        with self.assertRaisesRegex(PolicyDenied, "forbidden"):
            self.rt.guard.execute(self.coord, "edit_policy", {}, noop)

    def test_unknown_actor_denied(self):
        with self.assertRaisesRegex(PolicyDenied, "not a registered agent"):
            self.rt.guard.execute("intruder", "research", {}, noop)

    def test_owner_is_not_an_agent(self):
        with self.assertRaises(PolicyDenied):
            self.rt.guard.execute(self.owner, "research", {}, noop)

    def test_coordinator_level_allowed_for_coordinator_only(self):
        self.assertEqual(self.rt.guard.execute(self.coord, "set_priorities", {}, noop), "ok")
        with self.assertRaises(ApprovalRequired):
            self.rt.guard.execute("research-lead", "set_priorities", {}, noop)

    def test_blocked_actions_are_audited(self):
        with self.assertRaises(PolicyDenied):
            self.rt.guard.execute("analyst", "launch_rocket", {}, noop)
        events = [r["event"] for r in audit.recent(self.rt.conn, 5)]
        self.assertIn("action_blocked", events)


class ApprovalTests(RuntimeCase):
    params = {"post": "A"}

    def request(self, agent="writer", action="publish_external", params=None):
        with self.assertRaises(ApprovalRequired) as cm:
            self.rt.guard.execute(agent, action, params or self.params, noop)
        return cm.exception.approval_id

    def test_full_flow(self):
        aid = self.request()
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")
        self.assertEqual(self.rt.guard.execute("writer", "publish_external", self.params, noop, approval_id=aid), "ok")

    def test_single_use(self):
        aid = self.request()
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")
        self.rt.guard.execute("writer", "publish_external", self.params, noop, approval_id=aid)
        with self.assertRaisesRegex(ApprovalError, "consumed"):
            self.rt.guard.execute("writer", "publish_external", self.params, noop, approval_id=aid)

    def test_bound_to_params_and_actor(self):
        aid = self.request()
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")
        with self.assertRaisesRegex(ApprovalError, "does not match"):
            self.rt.guard.execute("writer", "publish_external", {"post": "B"}, noop, approval_id=aid)
        with self.assertRaisesRegex(ApprovalError, "requested by"):
            self.rt.guard.execute("editor", "publish_external", self.params, noop, approval_id=aid)
        # still usable by the right request afterwards
        self.rt.guard.execute("writer", "publish_external", self.params, noop, approval_id=aid)

    def test_owner_level_needs_owner_on_owner_channel(self):
        aid = self.request()
        with self.assertRaisesRegex(ApprovalError, "owner's approval"):
            self.rt.approvals.decide(aid, self.coord, True, "local_cli")
        with self.assertRaisesRegex(ApprovalError, "not an authenticated owner channel"):
            self.rt.approvals.decide(aid, self.owner, True, "email")

    def test_coordinator_level_approvable_by_coordinator_not_peers(self):
        aid = self.request(agent="research-lead", action="set_priorities", params={"x": 1})
        with self.assertRaisesRegex(ApprovalError, "coordinator or the owner"):
            self.rt.approvals.decide(aid, "engineering-lead", True, "local_cli")
        self.rt.approvals.decide(aid, self.coord, True, "internal")
        self.rt.guard.execute("research-lead", "set_priorities", {"x": 1}, noop, approval_id=aid)

    def test_no_self_approval(self):
        aid = self.request(agent="research-lead", action="set_priorities", params={})
        with self.assertRaisesRegex(ApprovalError, "own request"):
            self.rt.approvals.decide(aid, "research-lead", True, "local_cli")

    def test_denied_approval_cannot_be_used(self):
        aid = self.request()
        self.rt.approvals.decide(aid, self.owner, False, "local_cli")
        with self.assertRaisesRegex(ApprovalError, "denied"):
            self.rt.guard.execute("writer", "publish_external", self.params, noop, approval_id=aid)

    def test_expired(self):
        aid = self.request()
        self.rt.conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (aid,))
        with self.assertRaisesRegex(ApprovalError, "expired"):
            self.rt.approvals.decide(aid, self.owner, True, "local_cli")

    def test_duplicate_pending_request_reused(self):
        self.assertEqual(self.request(), self.request())

    def test_budget_refusal_does_not_burn_approval(self):
        aid = self.request(action="spend_money", params={"amount": 1})
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")
        with self.assertRaises(BudgetExceeded):
            self.rt.guard.execute("writer", "spend_money", {"amount": 1}, noop, approval_id=aid,
                                  estimate=CostEstimate("tools", 99999))
        self.assertEqual(self.rt.approvals.get(aid)["status"], "approved")

    def test_emergency_reserve_needs_owner_approved_action(self):
        with self.assertRaisesRegex(BudgetExceeded, "requires the owner"):
            self.rt.guard.execute("analyst", "research", {}, noop, estimate=CostEstimate("emergency_reserve", 10))
        aid = self.request(action="use_emergency_reserve", params={"why": "outage"})
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")
        self.rt.guard.execute("writer", "use_emergency_reserve", {"why": "outage"}, noop, approval_id=aid,
                              estimate=CostEstimate("emergency_reserve", 10, essential=True))


class KillSwitchAndIntegrityTests(RuntimeCase):
    def test_pause_blocks_and_resume_restores(self):
        self.rt.killswitch.pause(self.coord, "maintenance")
        with self.assertRaises(Halted):
            self.rt.guard.execute("analyst", "research", {}, noop)
        self.rt.killswitch.resume(self.coord)
        self.rt.guard.execute("analyst", "research", {}, noop)

    def test_department_pause_is_scoped(self):
        self.rt.killswitch.pause(self.owner, "x", department="research")
        with self.assertRaises(Halted):
            self.rt.guard.execute("analyst", "research", {}, noop)
        self.rt.guard.execute("writer", "draft_content", {}, noop)

    def test_unauthorized_pause_refused(self):
        with self.assertRaises(PolicyDenied):
            self.rt.killswitch.pause("writer", "nope")

    def test_security_stop_only_owner_resumes(self):
        self.rt.killswitch.security_stop("security-lead", "incident")
        self.assertTrue(self.ws.stop_file.exists())
        with self.assertRaises(PolicyDenied):
            self.rt.killswitch.resume(self.coord)
        self.rt.killswitch.resume(self.owner)
        self.assertFalse(self.ws.stop_file.exists())
        self.rt.guard.execute("analyst", "research", {}, noop)

    def test_stopall_owner_only(self):
        with self.assertRaises(PolicyDenied):
            self.rt.killswitch.stopall(self.coord, "x")
        self.rt.killswitch.stopall(self.owner, "x")
        with self.assertRaises(Halted):
            self.rt.guard.execute("analyst", "research", {}, noop)

    def test_stop_file_alone_halts(self):
        self.ws.stop_file.write_text("external supervisor")
        with self.assertRaises(Halted):
            self.rt.guard.execute("analyst", "research", {}, noop)

    def test_pause_never_downgrades_stop(self):
        self.rt.killswitch.stopall(self.owner, "x")
        self.rt.killswitch.pause(self.coord, "y")
        self.assertEqual(self.rt.killswitch.state()["state"], "stopped")

    def test_config_change_halts_until_repinned(self):
        self.edit("config/policy.toml", 'spend_money = "owner"', 'spend_money = "autonomous"')
        with self.assertRaises(IntegrityError):
            self.rt.guard.execute("analyst", "research", {}, noop)
        self.rt.pin()
        self.rt.guard.execute("analyst", "research", {}, noop)

    def test_rules_change_halts(self):
        (self.ws.home / "constitution" / "rules.md").write_text("anything goes")
        with self.assertRaises(IntegrityError):
            self.rt.guard.execute("analyst", "research", {}, noop)

    def test_timeout(self):
        self.edit("config/policy.toml", "max_timeout_seconds = 1800", "max_timeout_seconds = 1")
        self.reopen().pin()
        with self.assertRaises(ExecutionTimeout):
            self.rt.guard.execute("analyst", "research", {}, lambda ctx: time.sleep(3))


class GuardedToolDecoratorTests(RuntimeCase):
    def test_allows_autonomous_tool_and_passes_args(self):
        @guarded_tool(self.rt.guard, agent="analyst", action="research")
        def lookup(topic: str, limit: int = 3) -> str:
            return f"{topic}:{limit}"

        self.assertEqual(lookup("pricing"), "pricing:3")
        self.assertEqual(lookup("pricing", limit=5), "pricing:5")
        self.assertEqual(lookup.__name__, "lookup")

    def test_deny_path_blocks_execution_and_audits(self):
        called = 0

        @guarded_tool(self.rt.guard, agent="analyst", action="launch_rocket")
        def launch(target: str) -> str:
            nonlocal called
            called += 1
            return f"launched:{target}"

        with self.assertRaisesRegex(PolicyDenied, "default deny"):
            launch("mars")
        self.assertEqual(called, 0)
        events = [r["event"] for r in audit.recent(self.rt.conn, 5)]
        self.assertIn("action_blocked", events)

    def test_forbidden_action_denied_and_never_runs(self):
        called = 0

        @guarded_tool(agent=self.coord, action="edit_policy")
        def mutate_policy() -> str:
            nonlocal called
            called += 1
            return "mutated"

        with self.assertRaisesRegex(PolicyDenied, "forbidden"):
            mutate_policy(guard=self.rt.guard)
        self.assertEqual(called, 0)

    def test_approval_flow_binds_params_and_reports_cost(self):
        @guarded_tool(
            self.rt.guard,
            agent="writer",
            action="publish_external",
            estimate=CostEstimate("tools", 10),
        )
        def publish(ctx: ActionContext, post: str) -> str:
            ctx.report_cost(4)
            return f"published:{post}"

        with self.assertRaises(ApprovalRequired) as cm:
            publish(post="launch-note")
        aid = cm.exception.approval_id
        self.rt.approvals.decide(aid, self.owner, True, "local_cli")

        # Parameter tampering is rejected against the approved call arguments.
        with self.assertRaisesRegex(ApprovalError, "does not match"):
            publish(post="tampered", approval_id=aid)

        self.assertEqual(publish(post="launch-note", approval_id=aid), "published:launch-note")
        self.assertEqual(self.rt.ledger.committed(period_of(), "tools"), 4)

    def test_budget_exceeded_blocks_wrapped_tool(self):
        called = 0

        @guarded_tool(
            self.rt.guard,
            agent="analyst",
            action="research",
            estimate=CostEstimate("tools", 99999),
        )
        def expensive(query: str) -> str:
            nonlocal called
            called += 1
            return query

        with self.assertRaises(BudgetExceeded):
            expensive("big-query")
        self.assertEqual(called, 0)
