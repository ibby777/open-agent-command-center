"""Owner command line. The person at this terminal acts as the owner (channel `local_cli`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, audit
from .config import Workspace, fingerprint
from .db import get_meta
from .errors import ApprovalRequired, OaccError
from .guard import CostEstimate
from .orchestrator import Orchestrator
from .router import TaskProfile
from .runtime import Runtime
from .secretscan import scan_path

CHANNEL = "local_cli"


def _money(rt, cents) -> str:
    return rt.ledger.fmt(cents or 0)


def _parse_money(text: str) -> int:
    value = float(text)
    if value < 0:
        raise OaccError("amount cannot be negative")
    return int(round(value * 100))


# ---------- commands ----------
def cmd_init(args, ws: Workspace) -> int:
    created = ws.create()
    rt = Runtime.open(ws)
    fp = rt.pin()
    print(f"Workspace: {ws.home}")
    print("Created: " + (", ".join(created) if created else "nothing (existing files kept)"))
    print(f"Configuration pinned ({fp[:12]}…). Model mode: {rt.router.mode}.")
    print("Next: oacc team · oacc mission create --agent coordinator --objective \"...\" · oacc run")
    return 0


def cmd_team(args, rt: Runtime) -> int:
    r = rt.registry
    print(f"{r.name} — owner: {r.owner}, coordinator: {r.coordinator}")
    for d in r.departments.values():
        print(f"\n{d.name} [{d.id}]")
        for a in sorted(r.members(d.id), key=lambda a: (not a.is_head, a.id)):
            mark = "★" if a.is_head else "·"
            print(f"  {mark} {a.id:<20} {a.title:<22} tier={a.default_tier:<9} {a.focus}")
    return 0


def cmd_status(args, rt: Runtime) -> int:
    ks = rt.killswitch.state()
    print(f"Organization: {ks['state']}" + (f" ({ks.get('kind')} by {ks.get('set_by')}: {ks.get('reason')})"
                                            if ks["state"] != "running" else ""))
    try:
        rt.guard.check_integrity()
        print("Integrity: OK (configuration matches the pinned fingerprint)")
    except OaccError as exc:
        print(f"Integrity: FAILED — {exc}")
    print(f"Model mode: {rt.router.mode}")
    counts = rt.missions.counts()
    print("Missions: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"))
    print(f"Pending approvals: {len(rt.approvals.pending())}")
    rep = rt.ledger.report()
    print(f"Budget {rep['period']}: {_money(rt, rep['total_committed'])} of {_money(rt, rep['total_cap'])} committed")
    return 0


def cmd_mission(args, rt: Runtime) -> int:
    ms = rt.missions
    if args.mcmd == "create":
        budget = (_parse_money(args.budget) if args.budget is not None
                  else int(rt.policy.missions.get("default_budget_cents", 50)))
        mid = ms.create(objective=args.objective, agent=args.agent, created_by=rt.owner,
                        priority=args.priority, budget_cents=budget)
        m = ms.get(mid)
        print(f"{mid} -> {m['agent']} ({m['status']}), budget {_money(rt, budget)}")
        if m["review_flags"]:
            print(f"Blocked for your review ({m['review_flags']}). Release with: oacc mission release {mid}")
    elif args.mcmd == "list":
        rows = ms.list(status=args.status)
        if not rows:
            print("No missions.")
        for m in rows:
            indent = "  " * m["depth"]
            print(f"{indent}{m['id']}  {m['status']:<10} {m['agent']:<18} {m['objective'][:70]}")
    elif args.mcmd == "show":
        m = ms.get(args.id)
        for k in ("id", "status", "stage", "agent", "department", "objective", "priority", "parent_id", "depth",
                  "attempts", "max_attempts", "last_error", "quality_review", "review_flags", "created_at",
                  "updated_at"):
            print(f"{k:>15}: {m[k]}")
        print(f"{'budget':>15}: {_money(rt, m['budget_cents'])} (spent {_money(rt, m['actual_cents'])})")
        for p in json.loads(m["deliverables"]):
            print(f"{'deliverable':>15}: {rt.ws.home / p}")
        if args.output and m["deliverables"] != "[]":
            print("\n" + (rt.ws.home / json.loads(m["deliverables"])[-1]).read_text())
    elif args.mcmd == "cancel":
        ms.set_status(args.id, "cancelled", rt.owner, args.note or "")
        print(f"{args.id} cancelled")
    elif args.mcmd == "release":
        ms.set_status(args.id, "queued", rt.owner, "released by owner")
        print(f"{args.id} queued")
    return 0


def cmd_run(args, rt: Runtime) -> int:
    orch = Orchestrator(rt, worker_id=args.worker)
    steps = orch.run(max_steps=args.max_steps)
    print(f"Processed {steps} step(s).")
    waiting = [m for m in rt.missions.list(status="review") if rt.missions.reviewer_for(m) == rt.owner]
    for m in waiting:
        print(f"Waiting for your review: {m['id']}  ->  oacc mission show {m['id']} --output ; "
              f"oacc review {m['id']} --accept")
    if not rt.killswitch.is_running():
        print("Organization is halted: " + rt.killswitch.state()["state"])
    return 0


def cmd_review(args, rt: Runtime) -> int:
    rt.missions.review(args.id, rt.owner, args.accept, args.notes or ("accepted" if args.accept else "rejected"))
    print(f"{args.id} {'completed' if args.accept else 'sent back to the queue'}")
    return 0


def cmd_approvals(args, rt: Runtime) -> int:
    if args.acmd == "list":
        rows = rt.approvals.pending()
        if not rows:
            print("No pending approvals.")
        for a in rows:
            print(f"{a['id']}  [{a['required_level']}] {a['requested_by']} -> {a['action']} {a['params_json']}"
                  f"  est {_money(rt, a['estimate_cents'])}  expires {a['expires_at']}  — {a['reason'] or ''}")
    else:
        rt.approvals.decide(args.id, rt.owner, args.acmd == "approve", CHANNEL, args.note or "")
        print(f"{args.id} {'approved' if args.acmd == 'approve' else 'denied'}")
    return 0


def cmd_act(args, rt: Runtime) -> int:
    """Run a no-op action through the guard: shows exactly how the policy treats it."""
    params = json.loads(args.params) if args.params else {}
    est = CostEstimate(args.category, _parse_money(args.cost)) if args.cost else None
    try:
        rt.guard.execute(args.agent, args.action, params, lambda ctx: None, estimate=est,
                         approval_id=args.approval, reason=args.reason or "")
        print(f"ALLOWED: {args.agent} performed {args.action}")
        return 0
    except ApprovalRequired as exc:
        print(f"APPROVAL REQUIRED: {exc}\n  approve: oacc approvals approve {exc.approval_id}\n"
              f"  retry:   oacc act --agent {args.agent} --action {args.action} "
              f"{'--params ' + repr(args.params) + ' ' if args.params else ''}--approval {exc.approval_id}")
        return 3
    except OaccError as exc:
        print(f"BLOCKED ({type(exc).__name__}): {exc}")
        return 2


def cmd_budget(args, rt: Runtime) -> int:
    if args.bcmd == "charge":
        rt.ledger.record_external_charge(recorded_by=rt.owner, category=args.category,
                                         cents=_parse_money(args.amount), description=args.description)
        print("Recorded.")
    rep = rt.ledger.report()
    print(f"Budget {rep['period']} — {_money(rt, rep['total_committed'])} of {_money(rt, rep['total_cap'])} committed")
    for c, v in rep["categories"].items():
        print(f"  {c:<20} {_money(rt, v['committed']):>14} / {_money(rt, v['cap'])}")
    if rep["by_agent"]:
        print("By agent:")
        for k, v in rep["by_agent"].items():
            print(f"  {k:<20} actual {_money(rt, v['actual']):>12}  open {_money(rt, v['open'])}")
    return 0


def cmd_control(args, rt: Runtime) -> int:
    ks = rt.killswitch
    if args.command == "pause":
        ks.pause(rt.owner, args.reason, args.department)
    elif args.command == "resume":
        ks.resume(rt.owner, args.department)
    elif args.command == "stopall":
        ks.stopall(rt.owner, args.reason)
    elif args.command == "security-stop":
        ks.security_stop(rt.owner, args.reason)
    print(f"{args.command}: done. Organization is {ks.state()['state']}.")
    return 0


def cmd_audit(args, rt: Runtime) -> int:
    if args.aucmd == "verify":
        ok, msg = audit.verify(rt.conn)
        print(("OK: " if ok else "TAMPERED: ") + msg)
        return 0 if ok else 1
    for row in reversed(audit.recent(rt.conn, args.limit)):
        print(f"{row['id']:>5} {row['ts']} {row['actor']:<18} {row['event']:<22} {row['details'][:110]}")
    return 0


def cmd_policy(args, rt: Runtime) -> int:
    if args.pcmd == "pin":
        print(f"Pinned {rt.pin()}")
        return 0
    current, pinned = fingerprint(rt.ws.home), get_meta(rt.conn, "pinned_fingerprint")
    print(f"current: {current}\npinned:  {pinned}")
    print("OK" if current == pinned else "CHANGED — review the files, then run `oacc policy pin`")
    return 0 if current == pinned else 1


def cmd_models(args, rt: Runtime) -> int:
    if args.mocmd == "mode":
        rt.set_model_mode(args.mode)
        print(f"Model mode: {args.mode}")
        return 0
    print(f"Mode: {rt.router.mode}")
    for tier in rt.router.tiers:
        try:
            m = rt.router.route(TaskProfile(tier=tier))
            print(f"  {tier:<10} -> {m.id} ({m.provider})")
        except OaccError as exc:
            print(f"  {tier:<10} -> none ({exc})")
    return 0


def cmd_notifications(args, rt: Runtime) -> int:
    rows = rt.conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    for n in reversed(rows):
        print(f"{n['ts']} [{n['level']}] ({n['audience']}) {n['message']}")
    if not rows:
        print("No notifications.")
    return 0


def cmd_scan(args) -> int:
    findings = scan_path(Path(args.path))
    for path, line, name in findings:
        print(f"{path}:{line}: possible {name}")
    print(f"{len(findings)} finding(s).")
    return 1 if findings else 0


# ---------- parser ----------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="oacc", description="Open Agent Command Center — owner CLI")
    p.add_argument("--home", help="workspace directory (default: $OACC_HOME or ./oacc-workspace)")
    p.add_argument("--version", action="version", version=f"oacc {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create a workspace with the example organization and pin it")
    sub.add_parser("team", help="show the organization")
    sub.add_parser("status", help="kill switch, integrity, missions, approvals, budget")
    d = sub.add_parser("demo", help="run the offline demo in a temporary workspace")
    d.add_argument("--keep", action="store_true", help="keep the demo workspace afterwards")

    m = sub.add_parser("mission", help="create and inspect missions")
    msub = m.add_subparsers(dest="mcmd", required=True)
    mc = msub.add_parser("create")
    mc.add_argument("--agent", required=True)
    mc.add_argument("--objective", required=True)
    mc.add_argument("--budget", help="mission budget in currency units, e.g. 0.50")
    mc.add_argument("--priority", type=int, default=3)
    ml = msub.add_parser("list")
    ml.add_argument("--status")
    ms = msub.add_parser("show")
    ms.add_argument("id")
    ms.add_argument("--output", action="store_true", help="print the latest deliverable")
    mx = msub.add_parser("cancel")
    mx.add_argument("id")
    mx.add_argument("--note")
    mr = msub.add_parser("release", help="queue a mission blocked for owner review")
    mr.add_argument("id")

    r = sub.add_parser("run", help="process queued missions until idle")
    r.add_argument("--max-steps", type=int, default=500)
    r.add_argument("--worker", default="worker-1")

    rv = sub.add_parser("review", help="owner review of a mission")
    rv.add_argument("id")
    g = rv.add_mutually_exclusive_group(required=True)
    g.add_argument("--accept", action="store_true")
    g.add_argument("--reject", dest="accept", action="store_false")
    rv.add_argument("--notes")

    a = sub.add_parser("approvals", help="list / approve / deny approval requests")
    asub = a.add_subparsers(dest="acmd", required=True)
    asub.add_parser("list")
    for name in ("approve", "deny"):
        x = asub.add_parser(name)
        x.add_argument("id")
        x.add_argument("--note")

    ac = sub.add_parser("act", help="try an action as an agent through the guard (no-op body)")
    ac.add_argument("--agent", required=True)
    ac.add_argument("--action", required=True)
    ac.add_argument("--params", help="JSON object")
    ac.add_argument("--approval")
    ac.add_argument("--reason")
    ac.add_argument("--cost", help="estimated cost in currency units (reserves budget)")
    ac.add_argument("--category", default="tools")

    b = sub.add_parser("budget", help="budget report / record an external charge")
    bsub = b.add_subparsers(dest="bcmd")
    bc = bsub.add_parser("charge")
    bc.add_argument("--category", required=True)
    bc.add_argument("--amount", required=True)
    bc.add_argument("--description", required=True)

    for name in ("pause", "stopall", "security-stop"):
        x = sub.add_parser(name, help=f"emergency control: {name}")
        x.add_argument("--reason", required=True)
        if name == "pause":
            x.add_argument("--department")
    rs = sub.add_parser("resume", help="resume after pause/stop (owner)")
    rs.add_argument("--department")

    au = sub.add_parser("audit", help="verify or show the hash-chained audit log")
    ausub = au.add_subparsers(dest="aucmd", required=True)
    ausub.add_parser("verify")
    at = ausub.add_parser("tail")
    at.add_argument("--limit", type=int, default=30)

    po = sub.add_parser("policy", help="check or pin configuration integrity")
    posub = po.add_subparsers(dest="pcmd", required=True)
    posub.add_parser("check")
    posub.add_parser("pin")

    mo = sub.add_parser("models", help="show routing / switch offline|live")
    mosub = mo.add_subparsers(dest="mocmd")
    mm = mosub.add_parser("mode")
    mm.add_argument("mode", choices=["offline", "live"])

    n = sub.add_parser("notifications", help="show recent notifications")
    n.add_argument("--limit", type=int, default=20)

    sc = sub.add_parser("scan", help="scan files for secrets")
    sc.add_argument("path", nargs="?", default=".")
    return p


HANDLERS = {
    "team": cmd_team, "status": cmd_status, "mission": cmd_mission, "run": cmd_run, "review": cmd_review,
    "approvals": cmd_approvals, "act": cmd_act, "budget": cmd_budget, "pause": cmd_control,
    "resume": cmd_control, "stopall": cmd_control, "security-stop": cmd_control, "audit": cmd_audit,
    "policy": cmd_policy, "models": cmd_models, "notifications": cmd_notifications,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "scan":
            return cmd_scan(args)
        if args.command == "demo":
            from .demo import run_demo
            return run_demo(keep=args.keep)
        ws = Workspace.resolve(args.home)
        if args.command == "init":
            return cmd_init(args, ws)
        rt = Runtime.open(ws)
        try:
            return HANDLERS[args.command](args, rt)
        finally:
            rt.close()
    except OaccError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
