"""Wires the components of one workspace together."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import audit
from .approvals import Approvals
from .config import Config, Workspace, fingerprint
from .db import connect, get_meta, set_meta, tx
from .errors import ConfigError
from .guard import Guard
from .killswitch import KillSwitch
from .ledger import Ledger
from .missions import Missions
from .policy import Policy
from .providers import build_providers
from .registry import Registry
from .router import MODES, Router


@dataclass
class Runtime:
    ws: Workspace
    conn: object
    config: Config
    registry: Registry
    policy: Policy
    approvals: Approvals
    ledger: Ledger
    killswitch: KillSwitch
    guard: Guard
    missions: Missions
    router: Router
    providers: dict

    @classmethod
    def open(cls, ws: Workspace) -> "Runtime":
        if not ws.exists():
            raise ConfigError(f"no workspace at {ws.home} — run `oacc init` first")
        cfg = Config.load(ws.home)
        conn = connect(ws.db)
        registry = Registry(cfg.agents, cfg.models.get("tiers", []))
        policy = Policy(cfg.policy, registry)
        approvals = Approvals(conn, cfg.policy, registry)
        ledger = Ledger(conn, cfg.budget, registry)
        ks = KillSwitch(conn, ws.stop_file, registry.owner, policy.can_pause, policy.can_security_stop)
        guard = Guard(conn, ws.home, registry, policy, approvals, ledger, ks)
        missions = Missions(conn, registry, policy, ks)
        router = Router(cfg.models, ledger.usd_rate, get_meta(conn, "model_mode") or "offline")
        return cls(ws, conn, cfg, registry, policy, approvals, ledger, ks, guard, missions, router,
                   build_providers(cfg.models))

    @property
    def owner(self) -> str:
        return self.registry.owner

    def pin(self) -> str:
        """Owner approves the current policy/config files. Only reachable from the owner CLI."""
        fp = fingerprint(self.ws.home)
        pin_file = os.environ.get("OACC_PIN_FILE")
        if pin_file:
            Path(pin_file).write_text(fp + "\n")
        with tx(self.conn):
            set_meta(self.conn, "pinned_fingerprint", fp)
        audit.log(self.conn, self.owner, "policy_pinned", fingerprint=fp)
        return fp

    def set_model_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ConfigError(f"mode must be one of {MODES}")
        if mode == "live" and not any(m.provider != "mock" and m.enabled for m in self.router.models):
            raise ConfigError("no live model is enabled in config/models.toml")
        with tx(self.conn):
            set_meta(self.conn, "model_mode", mode)
        self.router.mode = mode
        audit.log(self.conn, self.owner, "model_mode", mode=mode)

    def close(self) -> None:
        self.conn.close()
