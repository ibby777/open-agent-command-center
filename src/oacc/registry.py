"""Agent registry: departments, heads, specialists and the reporting structure, validated on load."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import ConfigError

ID_RX = re.compile(r"^[a-z][a-z0-9_\-]{0,39}$")


@dataclass(frozen=True)
class Agent:
    id: str
    title: str
    department: str
    kind: str                 # head | specialist
    reports_to: str
    default_tier: str
    focus: str = ""
    keywords: tuple = ()
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def is_head(self) -> bool:
        return self.kind == "head"


@dataclass(frozen=True)
class Department:
    id: str
    name: str
    head: str


class Registry:
    def __init__(self, raw: dict, tiers: list[str]):
        org = raw.get("organization", {})
        self.name = org.get("name", "Organization")
        self.owner = org.get("owner", "owner")
        self.coordinator = org.get("coordinator", "")
        self.departments = {
            k: Department(k, v.get("name", k), v.get("head", "")) for k, v in raw.get("departments", {}).items()
        }
        self.agents: dict[str, Agent] = {}
        known = {"title", "department", "kind", "reports_to", "default_tier", "focus", "keywords"}
        for aid, v in raw.get("agents", {}).items():
            try:
                self.agents[aid] = Agent(
                    id=aid, title=v["title"], department=v["department"], kind=v["kind"],
                    reports_to=v["reports_to"], default_tier=v["default_tier"], focus=v.get("focus", ""),
                    keywords=tuple(k.lower() for k in v.get("keywords", [])),
                    extra={k: x for k, x in v.items() if k not in known})
            except KeyError as exc:
                raise ConfigError(f"agent {aid}: missing field {exc}") from None
        self._validate(tiers)

    def _validate(self, tiers: list[str]) -> None:
        problems = []
        if not ID_RX.match(self.owner):
            problems.append(f"invalid owner id {self.owner!r}")
        if self.owner in self.agents:
            problems.append(f"'{self.owner}' is the human owner and cannot be an agent id")
        if self.coordinator not in self.agents:
            problems.append(f"coordinator {self.coordinator!r} is not a registered agent")
        elif not self.agents[self.coordinator].is_head:
            problems.append("the coordinator must be a head")
        elif self.agents[self.coordinator].reports_to != self.owner:
            problems.append("the coordinator must report to the owner")
        for d in self.departments.values():
            if d.head not in self.agents:
                problems.append(f"department {d.id}: head {d.head!r} is not registered")
            elif self.agents[d.head].department != d.id or not self.agents[d.head].is_head:
                problems.append(f"department {d.id}: {d.head} must be a head in this department")
        for a in self.agents.values():
            if not ID_RX.match(a.id):
                problems.append(f"invalid agent id {a.id!r} (lowercase letters, digits, - and _)")
            if a.kind not in ("head", "specialist"):
                problems.append(f"{a.id}: kind must be head or specialist, not {a.kind!r}")
            if a.department not in self.departments:
                problems.append(f"{a.id}: unknown department {a.department!r}")
                continue
            if a.default_tier not in tiers:
                problems.append(f"{a.id}: unknown tier {a.default_tier!r}")
            if a.is_head and self.departments[a.department].head != a.id:
                problems.append(f"{a.id}: department {a.department} already has head "
                                f"{self.departments[a.department].head}")
            if a.kind == "specialist" and a.reports_to != self.departments[a.department].head:
                problems.append(f"{a.id}: specialists report to their department head")
            if a.is_head and a.id != self.coordinator and a.reports_to not in (self.coordinator, self.owner):
                problems.append(f"{a.id}: heads report to the coordinator or the owner")
        if problems:
            raise ConfigError("agent registry invalid:\n  " + "\n  ".join(problems))

    def get(self, agent_id: str) -> Agent:
        try:
            return self.agents[agent_id]
        except KeyError:
            raise ConfigError(f"unknown agent: {agent_id}") from None

    def is_agent(self, agent_id: str) -> bool:
        return agent_id in self.agents

    def head_of(self, department: str) -> str:
        return self.departments[department].head

    def members(self, department: str) -> list[Agent]:
        return [a for a in self.agents.values() if a.department == department]

    def specialists_of(self, head: str) -> list[Agent]:
        return [a for a in self.agents.values() if a.kind == "specialist" and a.reports_to == head]

    def heads(self) -> list[Agent]:
        return [a for a in self.agents.values() if a.is_head]
