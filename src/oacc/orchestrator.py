"""Orchestrator: runs queued missions through plan -> delegate -> work -> synthesize -> review.

Every model call goes through `Guard.execute("model_call", ...)`, so the kill switch, integrity
check, policy, budget reservation, timeout and audit apply to the orchestrator exactly as they would
to any other agent action.

Flow for a mission assigned to a head:
  plan        the head asks its model for sub-tasks and delegates them (coordinator -> heads,
              head -> its specialists); budget is split so sub-missions can never overspend the parent
  synthesize  when all sub-missions finished, the head combines their deliverables
  review      someone other than the author reviews it (head / coordinator / owner)
Specialists (and heads with nobody to delegate to) do the work directly.
"""
from __future__ import annotations

import json
import re

from . import audit
from .db import iso, notify, tx, utcnow
from .errors import (ApprovalRequired, BudgetExceeded, DelegationError, Halted, IntegrityError, OaccError,
                     PolicyDenied, ProviderError)
from .guard import CostEstimate
from .providers import Completion, Request, approx_tokens
from .router import TaskProfile
from .runtime import Runtime
from .secretscan import redact
from .untrusted import injection_flags, wrap


def _parse_json(text: str) -> dict | None:
    """Extract the first JSON object from a model reply (tolerates code fences and prose)."""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


class Orchestrator:
    def __init__(self, rt: Runtime, worker_id: str = "worker-1", log=print):
        self.rt, self.worker_id, self.log = rt, worker_id, log
        self.max_subtasks = int(rt.policy.missions.get("max_subtasks_per_plan", 4))
        self.owner_reviews = bool(rt.policy.review.get("owner_reviews_top_level", True))

    # ---------- model access ----------
    def system_prompt(self, agent_id: str) -> str:
        a = self.rt.registry.get(agent_id)
        return (f"You are {a.title} ({a.id}) at {self.rt.registry.name}. Focus: {a.focus}\n\n"
                f"Organization rules:\n{self.rt.config.rules}")

    def call_model(self, agent_id: str, mission_id: str | None, req: Request, essential: bool = False) -> Completion:
        rt = self.rt
        agent = rt.registry.get(agent_id)
        task = TaskProfile(tier=agent.default_tier,
                           context_tokens=approx_tokens(req.system + req.prompt) + 200,
                           expected_output_tokens=req.max_tokens)
        model = rt.router.route(task)
        estimate = rt.router.estimate_cents(model, task)
        provider = rt.providers[model.provider]
        rate = rt.ledger.usd_rate

        def run(ctx):
            c = provider.complete(model, req)
            ctx.report_cost(c.cost_usd * rate * 100)
            return c

        try:
            c = rt.guard.execute(agent_id, "model_call", {"model": model.id, "purpose": req.purpose}, run,
                                 mission_id=mission_id,
                                 estimate=CostEstimate("ai_api", estimate, essential, f"{req.purpose} via {model.id}"))
        except ProviderError as exc:
            if exc.retryable:
                rt.router.mark_unavailable(model.id, 300)
            raise
        with tx(rt.conn):
            rt.conn.execute(
                "INSERT INTO model_usage(ts, agent, mission_id, purpose, model, input_tokens, output_tokens, cost_cents) "
                "VALUES (?,?,?,?,?,?,?,?)", (iso(utcnow()), agent_id, mission_id, req.purpose, c.model,
                                             c.input_tokens, c.output_tokens, c.cost_usd * rate * 100))
        return c

    # ---------- loop ----------
    def run(self, max_steps: int = 500) -> int:
        """Process work until nothing runnable is left (or max_steps). Returns the number of steps."""
        steps = 0
        while steps < max_steps and self.step():
            steps += 1
        return steps

    def step(self) -> bool:
        ms = self.rt.missions
        ms.recover_expired()
        if not self.rt.killswitch.is_running():
            return False
        m = ms.claim_review(self.worker_id)
        if m:
            self.process_review(m)
            return True
        for agent in self.rt.registry.agents:
            m = ms.claim(agent, self.worker_id)
            if m:
                self.process(m)
                return True
        self._escalate_owner_reviews()
        return False

    def process(self, m: dict) -> None:
        ms = self.rt.missions
        try:
            if m["stage"] == "synthesize":
                self._synthesize(m)
            elif not self._plan(m):
                self._work(m)
        except (Halted, ApprovalRequired, IntegrityError) as exc:
            ms.release(m["id"], self.worker_id, f"waiting: {exc}", delay_s=30)
            self.log(f"  {m['id']} paused: {exc}")
        except (BudgetExceeded, PolicyDenied, DelegationError) as exc:
            ms.fail(m["id"], self.worker_id, str(exc), final=True)
            self.log(f"  {m['id']} failed: {exc}")
        except (ProviderError, OaccError) as exc:
            status = ms.fail(m["id"], self.worker_id, str(exc))
            self.log(f"  {m['id']} attempt failed ({status}): {exc}")

    # ---------- stages ----------
    def _candidates(self, agent_id: str) -> list:
        r = self.rt.registry
        if agent_id == r.coordinator:
            return [a for a in r.heads() if a.id != r.coordinator]
        return r.specialists_of(agent_id)

    def _plan(self, m: dict) -> bool:
        """Delegate to sub-missions if this agent leads others. Returns False to do the work directly."""
        rt = self.rt
        agent = rt.registry.get(m["agent"])
        cands = self._candidates(agent.id) if agent.is_head else []
        if not cands or m["depth"] >= rt.missions.max_depth:
            return False
        roster = "\n".join(f"- {c.id}: {c.title} — {c.focus}" for c in cands)
        req = Request(
            system=self.system_prompt(agent.id), purpose="plan", max_tokens=600,
            prompt=(f"Mission {m['id']}: {m['objective']}\n\nYou can delegate to:\n{roster}\n\n"
                    f"Reply with JSON only: {{\"subtasks\": [{{\"agent\": \"<id>\", \"objective\": \"...\"}}]}} "
                    f"with at most {self.max_subtasks} subtasks, or an empty list to do it yourself."),
            hint={"objective": m["objective"], "max_subtasks": self.max_subtasks,
                  "candidates": [{"id": c.id, "title": c.title, "keywords": list(c.keywords)} for c in cands]})
        reply = self.call_model(agent.id, m["id"], req)
        data = _parse_json(reply.text) or {}
        valid_ids = {c.id for c in cands}
        subtasks, seen = [], set()
        for s in data.get("subtasks", []) if isinstance(data.get("subtasks"), list) else []:
            if isinstance(s, dict) and s.get("agent") in valid_ids and s["agent"] not in seen \
                    and str(s.get("objective", "")).strip():
                seen.add(s["agent"])
                subtasks.append(s)
        subtasks = subtasks[:self.max_subtasks]
        if not subtasks:
            return False

        available = max(m["budget_cents"] - rt.ledger.mission_committed(m["id"]), 0)
        keep = available // 4                       # reserved for synthesis and review
        share = (available - keep) // len(subtasks)
        children = []
        for s in subtasks:
            try:
                cid = rt.missions.create(objective=str(s["objective"])[:2000], agent=s["agent"], created_by=agent.id,
                                         parent_id=m["id"], priority=m["priority"], budget_cents=share)
                children.append(cid)
            except DelegationError as exc:
                self.log(f"  delegation to {s['agent']} refused: {exc}")
        if not children:
            return False
        plan = "\n".join(f"- {cid} -> {s['agent']}: {s['objective']}" for cid, s in zip(children, subtasks))
        path = self._write(m["id"] + "-plan", f"# Plan for {m['id']}\n\n{m['objective']}\n\n{plan}\n")
        rt.missions.delegated(m["id"], self.worker_id, children, path)
        self.log(f"  {agent.id} delegated {m['id']} -> {', '.join(children)}")
        return True

    def _work(self, m: dict) -> None:
        agent = self.rt.registry.get(m["agent"])
        req = Request(system=self.system_prompt(agent.id), purpose="work", max_tokens=1500,
                      prompt=f"Mission {m['id']}: {m['objective']}\n\nDeliver the result in Markdown.",
                      hint={"objective": m["objective"], "agent_title": agent.title})
        reply = self.call_model(agent.id, m["id"], req)
        path = self._write(m["id"], reply.text)
        self.rt.missions.submit(m["id"], self.worker_id, [path], [f"model:{reply.model}"])
        self.log(f"  {agent.id} finished {m['id']} -> review")

    def _synthesize(self, m: dict) -> None:
        agent = self.rt.registry.get(m["agent"])
        children = [c for c in self.rt.missions.list() if c["parent_id"] == m["id"]]
        results, hint_children = [], []
        for c in children:
            text = self._read_deliverable(c) if c["status"] == "completed" else f"({c['status']}: {c['last_error'] or ''})"
            results.append(wrap(f"{c['id']} by {c['agent']}", text[:6000]))
            hint_children.append({"agent": c["agent"], "summary": f"{c['id']} {c['status']}"})
        req = Request(system=self.system_prompt(agent.id), purpose="synthesize", max_tokens=1500,
                      prompt=f"Mission {m['id']}: {m['objective']}\n\nCombine your team's results:\n\n"
                             + "\n\n".join(results),
                      hint={"objective": m["objective"], "children": hint_children})
        reply = self.call_model(agent.id, m["id"], req)
        path = self._write(m["id"], reply.text)
        self.rt.missions.submit(m["id"], self.worker_id, [path], [f"children:{','.join(c['id'] for c in children)}"])
        self.log(f"  {agent.id} synthesized {m['id']} -> review")

    def process_review(self, m: dict) -> None:
        ms = self.rt.missions
        reviewer = ms.reviewer_for(m)
        text = self._read_deliverable(m)
        flags = injection_flags(text)
        if flags:
            audit.log(self.rt.conn, reviewer, "injection_flagged", mission=m["id"], patterns=flags[:5])
        req = Request(system=self.system_prompt(reviewer), purpose="review", max_tokens=300,
                      prompt=(f"Review the deliverable for mission {m['id']}: {m['objective']}\n\n"
                              f"{wrap(m['agent'], text[:12000])}\n\n"
                              "Reply with JSON only: {\"accept\": true|false, \"notes\": \"...\"}"),
                      hint={"objective": m["objective"]})
        try:
            reply = self.call_model(reviewer, None, req)
        except OaccError as exc:
            ms.unclaim_review(m["id"], self.worker_id)
            self.log(f"  review of {m['id']} postponed: {exc}")
            return
        data = _parse_json(reply.text) or {}
        accept = data.get("accept") is True
        notes = str(data.get("notes") or "reviewer reply could not be parsed")[:1000]
        ms.review(m["id"], reviewer, accept, notes)
        self.log(f"  {reviewer} {'accepted' if accept else 'rejected'} {m['id']}")

    # ---------- helpers ----------
    def _escalate_owner_reviews(self) -> None:
        rt = self.rt
        for m in rt.missions.list(status="review"):
            if rt.missions.reviewer_for(m) != rt.owner:
                continue
            if not self.owner_reviews:
                rt.missions.review(m["id"], rt.owner, True, "auto-accepted (owner_reviews_top_level = false)")
                continue
            key = f"owner_review_notified:{m['id']}"
            with tx(rt.conn):
                if rt.conn.execute("SELECT 1 FROM meta WHERE key=?", (key,)).fetchone():
                    continue
                rt.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (key, iso(utcnow())))
                notify(rt.conn, "info", "owner",
                       f"{m['id']} is ready for your review: oacc review {m['id']} --accept | --reject")

    def _write(self, name: str, text: str) -> str:
        d = self.rt.ws.deliverables
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.md"
        path.write_text(redact(text))
        return str(path.relative_to(self.rt.ws.home))

    def _read_deliverable(self, m: dict) -> str:
        paths = json.loads(m["deliverables"] or "[]")
        if not paths:
            return ""
        home = self.rt.ws.home.resolve()
        p = (home / paths[-1]).resolve()
        if home not in p.parents or not p.exists():
            return ""
        return p.read_text()
