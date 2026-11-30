"""Free, offline demo: a guided tour of every control, using the mock model in a temporary workspace."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from . import audit
from .config import Workspace
from .errors import ApprovalError, ApprovalRequired, BudgetExceeded, Halted, IntegrityError, PolicyDenied
from .guard import CostEstimate
from .orchestrator import Orchestrator
from .runtime import Runtime


def _h(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 66 - len(title)))


def run_demo(keep: bool = False, home: Path | None = None) -> int:
    tmp = Path(home) if home else Path(tempfile.mkdtemp(prefix="oacc-demo-"))
    ws = Workspace(tmp)
    ws.create()
    rt = Runtime.open(ws)
    rt.pin()
    owner, coord = rt.owner, rt.registry.coordinator
    noop = lambda ctx: "done"  # noqa: E731
    try:
        _h("1. Organization")
        print(f"{rt.registry.name}: owner '{owner}', coordinator '{coord}', {len(rt.registry.agents)} agents "
              f"in {len(rt.registry.departments)} departments. Model mode: {rt.router.mode} (no network, $0).")

        _h("2. Delegation: the owner gives the coordinator a mission")
        mid = rt.missions.create(objective="Research competitors and write a launch announcement for our product",
                                 agent=coord, created_by=owner, budget_cents=100)
        print(f"Created {mid}. Running the orchestrator…")
        Orchestrator(rt, log=print).run()
        for m in rt.missions.list():
            print(f"  {'  ' * m['depth']}{m['id']} {m['status']:<9} {m['agent']}")
        print("The coordinator's result waits for the owner's review. Owner accepts:")
        rt.missions.review(mid, owner, True, "Looks good")
        print(f"  {mid} -> {rt.missions.get(mid)['status']}")

        _h("3. Human approval for an external action")
        params = {"channel": "blog", "post": "launch-announcement"}
        try:
            rt.guard.execute("content-lead", "publish_external", params, noop)
        except ApprovalRequired as exc:
            aid = exc.approval_id
            print(f"content-lead tried to publish -> blocked, approval {aid} requested")
        try:
            rt.approvals.decide(aid, coord, True, "local_cli")
        except ApprovalError as exc:
            print(f"coordinator tries to approve -> refused: {exc}")
        rt.approvals.decide(aid, owner, True, "local_cli")
        print(f"owner approves {aid}")
        try:
            rt.guard.execute("content-lead", "publish_external", {"channel": "blog", "post": "OTHER"}, noop,
                             approval_id=aid)
        except ApprovalError as exc:
            print(f"reusing it for different parameters -> refused: {exc}")
        print("exact request with the approval ->", rt.guard.execute("content-lead", "publish_external", params,
                                                                      noop, approval_id=aid))
        try:
            rt.guard.execute("content-lead", "publish_external", params, noop, approval_id=aid)
        except ApprovalError as exc:
            print(f"using it a second time -> refused: {exc}")

        _h("4. Default deny and forbidden actions")
        for agent, action in (("developer", "edit_policy"), ("writer", "mine_crypto")):
            try:
                rt.guard.execute(agent, action, {}, noop)
            except PolicyDenied as exc:
                print(f"{agent} -> {action}: denied ({exc})")

        _h("5. Budget limits")
        rt.ledger.record_external_charge(recorded_by=owner, category="tools", cents=750,
                                         description="hosting (simulated)")
        print(f"recorded a simulated {rt.ledger.fmt(750)} hosting bill in 'tools' (cap {rt.ledger.fmt(1000)})")
        try:
            rt.guard.execute("developer", "run_code_sandbox", {"job": "load-test"}, noop,
                             estimate=CostEstimate("tools", 100))
        except BudgetExceeded as exc:
            print(f"developer wants to spend {rt.ledger.fmt(100)} more -> refused: {exc}")
        try:
            rt.guard.execute("developer", "run_code_sandbox", {"job": "x"}, noop,
                             estimate=CostEstimate("emergency_reserve", 10))
        except BudgetExceeded as exc:
            print(f"emergency reserve without owner unlock -> refused: {exc}")

        _h("6. Emergency controls")
        rt.killswitch.security_stop("security-lead", "suspicious activity (demo)")
        try:
            rt.guard.execute("analyst", "research", {"q": "anything"}, noop)
        except Halted as exc:
            print(f"after security-lead's security stop, analyst's action -> {exc}")
        try:
            rt.killswitch.resume(coord)
        except PolicyDenied as exc:
            print(f"coordinator tries to resume -> refused: {exc}")
        rt.killswitch.resume(owner)
        print("owner resumes -> organization is", rt.killswitch.state()["state"])

        _h("7. Tamper-evident configuration")
        policy = ws.home / "config" / "policy.toml"
        original = policy.read_text()
        policy.write_text(original.replace('spend_money = "owner"', 'spend_money = "autonomous"'))
        try:
            rt.guard.execute("writer", "spend_money", {"amount": 1}, noop)
        except IntegrityError as exc:
            print(f"policy.toml edited to let agents spend money -> every action halted: {str(exc)[:70]}…")
        policy.write_text(original)
        print("file restored -> fingerprint matches again:", rt.guard.execute("writer", "draft_content", {}, noop))

        _h("8. Audit trail")
        ok, msg = audit.verify(rt.conn)
        print(msg)
        rt.conn.execute("UPDATE audit SET details='{}' WHERE id=3")
        ok, msg = audit.verify(rt.conn)
        print(f"after editing one row directly in SQLite -> {msg}")

        _h("Done")
        print(f"Workspace: {ws.home}" + ("" if keep else " (deleted; use --keep to inspect it)"))
        return 0
    finally:
        rt.close()
        if not keep and home is None:
            shutil.rmtree(tmp, ignore_errors=True)
