"""Authority policy evaluation (default deny) and delegation rules."""
from __future__ import annotations

from dataclasses import dataclass

from .errors import ConfigError
from .registry import Registry

LEVELS = ("autonomous", "coordinator", "owner", "forbidden")


@dataclass(frozen=True)
class Decision:
    outcome: str                        # allow | approval | deny
    level: str | None
    reason: str
    approver_level: str | None = None   # coordinator | owner when outcome == approval


class Policy:
    def __init__(self, raw: dict, registry: Registry):
        self.registry = registry
        self.actions: dict[str, str] = dict(raw.get("actions", {}))
        bad = {a: lvl for a, lvl in self.actions.items() if lvl not in LEVELS}
        if bad:
            raise ConfigError(f"invalid policy levels: {bad} (allowed: {', '.join(LEVELS)})")
        self.delegation = raw.get("delegation", {})
        self.execution = raw.get("execution", {})
        self.missions = raw.get("missions", {})
        self.review = raw.get("review", {})
        controls = raw.get("controls", {})
        self.can_pause = set(controls.get("pause", [registry.coordinator]))
        self.can_security_stop = set(controls.get("security_stop", [registry.coordinator]))
        for who in self.can_pause | self.can_security_stop:
            if not registry.is_agent(who):
                raise ConfigError(f"policy [controls]: {who!r} is not a registered agent")

    def evaluate(self, actor: str, action: str) -> Decision:
        r = self.registry
        if not r.is_agent(actor):
            # The owner acts through owner channels (the CLI), never through the agent runtime.
            return Decision("deny", None, f"'{actor}' is not a registered agent")
        level = self.actions.get(action)
        if level is None:
            return Decision("deny", None, f"action '{action}' is not in the policy (default deny)")
        if level == "forbidden":
            return Decision("deny", level, f"action '{action}' is forbidden for agents")
        if level == "autonomous":
            return Decision("allow", level, "autonomous action")
        if level == "coordinator":
            if actor == r.coordinator:
                return Decision("allow", level, "within the coordinator's authority")
            return Decision("approval", level, "requires the coordinator's approval", "coordinator")
        return Decision("approval", level, "requires the owner's approval", "owner")

    def may_delegate(self, delegator: str, assignee: str) -> tuple[bool, str]:
        """Who may assign missions to whom without extra authorization."""
        r = self.registry
        if delegator == r.owner:
            return r.is_agent(assignee), "the owner may assign any mission"
        if not r.is_agent(delegator) or not r.is_agent(assignee):
            return False, "unknown agent"
        d, a = r.get(delegator), r.get(assignee)
        if delegator == assignee:
            return True, "self-assignment"
        if delegator == r.coordinator:
            return True, "the coordinator coordinates all departments"
        if assignee == r.coordinator:
            return True, "requests may always go up to the coordinator, who decides"
        if d.is_head and a.department == d.department:
            return True, "head delegating within own department"
        if d.is_head and a.is_head:
            return False, "cross-department work between heads goes through the coordinator"
        return False, f"{delegator} may not delegate to {assignee}"
