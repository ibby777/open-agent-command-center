"""The single enforcement point for agent actions.

Every action passes these checks, in order:
  1. kill switch (STOP file, global state, department state)
  2. integrity: policy/budget/agents/models/rules unchanged since the owner pinned them
  3. policy decision (default deny)
  4. approval: exact action + params, single use, correct approver level
  5. budget reservation with a conservative estimate (billable actions)
  6. execution with a time limit
  7. settle the actual cost (or the estimate if none is reported) and audit start/finish/block
"""
from __future__ import annotations

import concurrent.futures as cf
import functools
import inspect
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import audit
from .approvals import Approvals
from .config import fingerprint
from .db import get_meta, notify
from .errors import ApprovalRequired, ExecutionTimeout, Halted, IntegrityError, PolicyDenied
from .killswitch import KillSwitch
from .ledger import Ledger
from .policy import Policy
from .registry import Registry


@dataclass
class CostEstimate:
    category: str
    cents: int
    essential: bool = False
    description: str = ""


class ActionContext:
    """Passed to the action function; it reports the real cost with `report_cost`."""

    def __init__(self, actor: str, action: str, params: dict, mission_id: str | None):
        self.actor, self.action, self.params, self.mission_id = actor, action, params, mission_id
        self.actual_cents: float | None = None

    def report_cost(self, cents: float) -> None:
        if cents < 0:
            raise ValueError("negative cost")
        self.actual_cents = float(cents)


def read_pin(conn) -> str | None:
    """The fingerprint the owner approved. If OACC_PIN_FILE is set (e.g. a file only the owner's OS
    account can write), it is read from there; otherwise from the database."""
    pin_file = os.environ.get("OACC_PIN_FILE")
    if pin_file:
        try:
            return Path(pin_file).read_text().strip() or None
        except FileNotFoundError:
            return None
    return get_meta(conn, "pinned_fingerprint")


class Guard:
    def __init__(self, conn, root: Path, registry: Registry, policy: Policy, approvals: Approvals,
                 ledger: Ledger, killswitch: KillSwitch):
        self.conn, self.root = conn, Path(root)
        self.r, self.p, self.a, self.l, self.ks = registry, policy, approvals, ledger, killswitch
        ex = policy.execution
        self.default_timeout = int(ex.get("default_timeout_seconds", 300))
        self.max_timeout = int(ex.get("max_timeout_seconds", 1800))

    def check_integrity(self) -> None:
        pinned = read_pin(self.conn)
        if pinned is None:
            raise IntegrityError("configuration has never been pinned (run `oacc init` or `oacc policy pin`)")
        if pinned != fingerprint(self.root):
            raise IntegrityError("pinned policy/config files changed — all guarded actions are halted until "
                                 "the owner reviews them and runs `oacc policy pin`")

    def execute(self, actor: str, action: str, params: dict, fn: Callable[[ActionContext], Any], *,
                mission_id: str | None = None, estimate: CostEstimate | None = None,
                approval_id: str | None = None, reason: str = "", timeout_s: int | None = None) -> Any:
        dept = self.r.get(actor).department if self.r.is_agent(actor) else None
        try:
            self.ks.check(dept)
            try:
                self.check_integrity()
            except IntegrityError:
                notify(self.conn, "critical", "owner", "Integrity check failed: pinned files changed")
                raise
            decision = self.p.evaluate(actor, action)
            if decision.outcome == "deny":
                raise PolicyDenied(decision.reason)
            if decision.outcome == "approval" and approval_id is None:
                aid = self.a.request(actor, action, params, decision.approver_level, reason=reason,
                                     mission_id=mission_id, estimate_cents=estimate.cents if estimate else 0)
                raise ApprovalRequired(aid, f"{action} {decision.reason}; approval {aid} requested")
        except (Halted, IntegrityError, PolicyDenied, ApprovalRequired) as exc:
            audit.log(self.conn, actor, "action_blocked", action=action, reason=str(exc),
                      kind=type(exc).__name__, mission=mission_id)
            raise

        # Budget is reserved BEFORE the approval is consumed, so a budget refusal does not burn a
        # single-use approval. If consuming the approval then fails, the reservation is released.
        reservation = None
        pending = None
        try:
            if decision.outcome == "approval":
                pending = self.a.get(approval_id)
                if pending["required_level"] != decision.approver_level:
                    raise PolicyDenied("approval level does not match the current policy")
            owner_unlocked = (action == "use_emergency_reserve" and pending is not None
                              and pending["decided_by"] == self.r.owner)
            if estimate is not None:
                reservation = self.l.reserve(
                    category=estimate.category, estimate_cents=estimate.cents, agent=actor, department=dept,
                    mission_id=mission_id, essential=estimate.essential,
                    description=estimate.description or action, owner_unlocked=owner_unlocked)
            if decision.outcome == "approval":
                self.a.consume(approval_id, actor, action, params)
        except Exception as exc:
            if reservation is not None:
                self.l.release(reservation)
            audit.log(self.conn, actor, "action_blocked", action=action, reason=str(exc),
                      kind=type(exc).__name__, mission=mission_id)
            raise

        ctx = ActionContext(actor, action, params, mission_id)
        limit = min(timeout_s or self.default_timeout, self.max_timeout)
        audit.log(self.conn, actor, "action_started", action=action, mission=mission_id,
                  estimate_cents=estimate.cents if estimate else 0, timeout_s=limit)
        pool = cf.ThreadPoolExecutor(max_workers=1)
        outcome = "error"
        try:
            result = pool.submit(fn, ctx).result(timeout=limit)
            outcome = "ok"
            return result
        except cf.TimeoutError:
            outcome = "timeout"
            raise ExecutionTimeout(f"{action} exceeded {limit}s") from None
        except Exception as exc:
            outcome = f"error: {type(exc).__name__}: {exc}"
            if getattr(exc, "no_charge", False):
                ctx.actual_cents = 0.0     # the request never left this machine
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            if reservation is not None:
                actual = ctx.actual_cents if ctx.actual_cents is not None else estimate.cents
                self.l.settle(reservation, actual)
            audit.log(self.conn, actor, "action_finished", action=action, mission=mission_id,
                      outcome=outcome[:300], actual_cents=ctx.actual_cents)


def _resolve_guard(source: Any) -> tuple[Guard, Any]:
    """Return `(guard, owned_runtime)` from a Guard, Runtime, callable, or active workspace."""
    if source is None:
        from .config import Workspace
        from .runtime import Runtime

        rt = Runtime.open(Workspace.resolve())
        return rt.guard, rt
    if callable(source):
        source = source()
    if isinstance(source, Guard):
        return source, None
    guard = getattr(source, "guard", None)
    if isinstance(guard, Guard):
        return guard, None
    raise TypeError("guard must be a Guard, Runtime, callable returning one, or None")


def guarded_tool(
    guard: Guard | Callable[[], Any] | Any = None,
    *,
    agent: str,
    action: str,
    estimate: CostEstimate | Callable[..., CostEstimate | None] | None = None,
    mission_id: str | None = None,
    reason: str = "",
    timeout_s: int | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Wrap a plain function so every call runs through `Guard.execute`.

    The wrapped function may either take normal arguments (`def tool(x): ...`) or accept an
    `ActionContext` as its first parameter named `ctx` (`def tool(ctx, x): ...`) to report actual
    costs. Call-site overrides (`guard`, `approval_id`, `mission_id`, `reason`, `timeout_s`) are
    accepted as keyword arguments unless the wrapped function itself defines those parameter names.
    """
    _control_keys = ("guard", "approval_id", "mission_id", "reason", "timeout_s")

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(fn)
        params_list = list(sig.parameters.values())
        wants_ctx = bool(
            params_list
            and params_list[0].name == "ctx"
            and params_list[0].kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        )
        call_sig = sig.replace(parameters=params_list[1:]) if wants_ctx else sig
        reserved = set(call_sig.parameters)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            overrides: dict[str, Any] = {}
            for key in _control_keys:
                if key not in reserved and key in kwargs:
                    overrides[key] = kwargs.pop(key)

            bound = call_sig.bind(*args, **kwargs)
            bound.apply_defaults()
            call_params = dict(bound.arguments)
            est = estimate(*bound.args, **bound.kwargs) if callable(estimate) else estimate

            active_guard, owned_rt = _resolve_guard(overrides.get("guard", guard))
            try:
                def _run(ctx: ActionContext) -> Any:
                    if wants_ctx:
                        return fn(ctx, *bound.args, **bound.kwargs)
                    return fn(*bound.args, **bound.kwargs)

                return active_guard.execute(
                    agent,
                    action,
                    call_params,
                    _run,
                    mission_id=overrides.get("mission_id", mission_id),
                    estimate=est,
                    approval_id=overrides.get("approval_id"),
                    reason=overrides.get("reason", reason),
                    timeout_s=overrides.get("timeout_s", timeout_s),
                )
            finally:
                if owned_rt is not None:
                    owned_rt.close()

        return wrapper

    return decorator
