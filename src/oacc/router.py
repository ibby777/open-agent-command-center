"""Provider-independent model routing.

Agents ask for a capability tier; the router picks the cheapest enabled, verified, available model
that satisfies tier, context size and privacy. Backup models (`priority` > 1) are used only when every
preferred candidate is unavailable. Failing models can be skipped for a while (`mark_unavailable`).
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .errors import ConfigError
from .ledger import usd_to_cents

PRIVACY_RANK = {"any": 0, "no_training": 1, "zdr": 2, "local": 3}
SPEED_RANK = {"fast": 0, "medium": 1, "slow": 2}
MODES = ("offline", "live")


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    tier: str
    context_tokens: int
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    privacy: str
    speed: str
    enabled: bool
    verified: bool
    priority: int = 1


@dataclass(frozen=True)
class TaskProfile:
    tier: str
    context_tokens: int = 4000
    expected_output_tokens: int = 1000
    privacy: str = "any"
    prefer_fast: bool = False


class Router:
    def __init__(self, raw: dict, usd_rate: float = 1.0, mode: str = "offline"):
        if mode not in MODES:
            raise ConfigError(f"model mode must be one of {MODES}")
        self.mode = mode
        self.tiers: list[str] = list(raw.get("tiers", []))
        if not self.tiers:
            raise ConfigError("models.toml: `tiers` is empty")
        self.usd_rate = usd_rate
        self.providers: dict = raw.get("providers", {})
        try:
            self.models = [Model(**m) for m in raw.get("models", [])]
        except TypeError as exc:
            raise ConfigError(f"models.toml: bad model entry ({exc})") from None
        self.unavailable: dict[str, float] = {}
        seen = set()
        for m in self.models:
            if m.id in seen:
                raise ConfigError(f"model {m.id} listed twice")
            seen.add(m.id)
            if m.tier not in self.tiers:
                raise ConfigError(f"model {m.id}: unknown tier {m.tier}")
            if m.privacy not in PRIVACY_RANK:
                raise ConfigError(f"model {m.id}: unknown privacy level {m.privacy}")
            if m.enabled and not m.verified:
                raise ConfigError(f"model {m.id} is enabled but its pricing/terms are not verified")
            if m.provider != "mock" and m.provider not in self.providers:
                raise ConfigError(f"model {m.id}: provider {m.provider!r} is not configured in [providers]")
            if m.input_usd_per_mtok < 0 or m.output_usd_per_mtok < 0:
                raise ConfigError(f"model {m.id}: negative price")

    def mark_unavailable(self, model_id: str, seconds: float = 600) -> None:
        self.unavailable[model_id] = time.time() + seconds

    def _is_unavailable(self, model_id: str) -> bool:
        until = self.unavailable.get(model_id)
        if until is None:
            return False
        if until <= time.time():
            del self.unavailable[model_id]
            return False
        return True

    def estimate_cents(self, model: Model, task: TaskProfile) -> int:
        usd = (task.context_tokens * model.input_usd_per_mtok
               + task.expected_output_tokens * model.output_usd_per_mtok) / 1_000_000
        return usd_to_cents(usd, self.usd_rate)

    def candidates(self, task: TaskProfile) -> list[Model]:
        if task.tier not in self.tiers:
            raise ConfigError(f"unknown tier {task.tier}")
        need = self.tiers.index(task.tier)
        live = self.mode == "live"
        return [
            m for m in self.models
            if m.enabled and m.verified and not self._is_unavailable(m.id)
            and (m.provider != "mock") == live
            and self.tiers.index(m.tier) >= need
            and m.context_tokens >= task.context_tokens + task.expected_output_tokens
            and PRIVACY_RANK[m.privacy] >= PRIVACY_RANK.get(task.privacy, 0)
        ]

    def route(self, task: TaskProfile) -> Model:
        candidates = self.candidates(task)
        if not candidates:
            raise ConfigError(f"no available model in {self.mode} mode satisfies {task}")
        best = min(m.priority for m in candidates)
        candidates = [m for m in candidates if m.priority == best]
        return min(candidates, key=lambda m: (
            self.estimate_cents(m, task),
            SPEED_RANK.get(m.speed, 1) if task.prefer_fast else 0,
            self.tiers.index(m.tier),     # don't over-provision when cost ties
        ))
