"""Workspace layout, configuration loading and the integrity fingerprint of pinned files."""
from __future__ import annotations

import hashlib
import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

DEFAULTS = Path(__file__).resolve().parent / "defaults"

# Files whose content the owner pins. Any change halts guarded actions until re-pinned.
PINNED_FILES = (
    "config/policy.toml",
    "config/budget.toml",
    "config/agents.toml",
    "config/models.toml",
    "constitution/rules.md",
)


@dataclass(frozen=True)
class Workspace:
    """A directory holding one organization: config/, constitution/ and var/ (state, gitignored)."""
    home: Path

    @property
    def var(self) -> Path:
        return self.home / "var"

    @property
    def db(self) -> Path:
        return self.var / "oacc.db"

    @property
    def stop_file(self) -> Path:
        return self.var / "STOP"

    @property
    def deliverables(self) -> Path:
        return self.var / "deliverables"

    @classmethod
    def resolve(cls, home: str | os.PathLike | None = None) -> "Workspace":
        return cls(Path(home or os.environ.get("OACC_HOME") or "oacc-workspace").expanduser().resolve())

    def exists(self) -> bool:
        return all((self.home / rel).exists() for rel in PINNED_FILES)

    def create(self) -> list[str]:
        """Copy the default configuration into the workspace. Existing files are never overwritten."""
        created = []
        for rel in PINNED_FILES:
            dst = self.home / rel
            if dst.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(DEFAULTS / rel, dst)
            created.append(rel)
        self.var.mkdir(parents=True, exist_ok=True)
        gi = self.home / ".gitignore"
        if not gi.exists():
            gi.write_text("var/\n")
        return created


def load_toml(root: Path, rel: str) -> dict:
    path = root / rel
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"missing config file: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {rel}: {exc}") from exc


def fingerprint(root: Path) -> str:
    """SHA-256 over all pinned files (path + content), order-stable."""
    h = hashlib.sha256()
    for rel in PINNED_FILES:
        path = root / rel
        if not path.exists():
            raise ConfigError(f"pinned file missing: {rel}")
        h.update(rel.encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


@dataclass
class Config:
    root: Path
    policy: dict
    budget: dict
    agents: dict
    models: dict
    rules: str

    @classmethod
    def load(cls, root: Path) -> "Config":
        rules_path = root / "constitution" / "rules.md"
        if not rules_path.exists():
            raise ConfigError(f"missing {rules_path}")
        return cls(
            root=root,
            policy=load_toml(root, "config/policy.toml"),
            budget=load_toml(root, "config/budget.toml"),
            agents=load_toml(root, "config/agents.toml"),
            models=load_toml(root, "config/models.toml"),
            rules=rules_path.read_text(),
        )
