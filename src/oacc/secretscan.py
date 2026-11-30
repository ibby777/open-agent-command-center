"""Secret detection and redaction for audit logs, deliverables and outgoing text.

Heuristic: it catches common credential formats. It is a safety net, not a guarantee — keep real
secrets in environment variables or a secret manager, never in config, prompts or the database.
"""
from __future__ import annotations

import re
from pathlib import Path

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openrouter_key", re.compile(r"\bsk-or-[A-Za-z0-9_\-]{20,}")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("url_credentials", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]+:[^\s/@]{4,}@")),
    ("assignment", re.compile(
        r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|seed phrase|mnemonic)\b"
        r"\s*[:=]\s*['\"]?[^\s'\"]{6,}")),
]


def find_secrets(text: str) -> list[str]:
    return [name for name, rx in PATTERNS if rx.search(text or "")]


def contains_secret(text: str) -> bool:
    return bool(find_secrets(text))


def redact(text: str) -> str:
    out = text or ""
    for name, rx in PATTERNS:
        out = rx.sub(f"[REDACTED:{name}]", out)
    return out


SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "var", "build", "dist"}


def scan_path(root: Path, allow: set[str] | None = None) -> list[tuple[str, int, str]]:
    """Scan text files under `root`. Returns (relative path, line number, pattern name) per finding.
    Lines containing `oacc-scan: allow` are skipped (for documented test fixtures)."""
    root = Path(root)
    findings = []
    files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
    for path in files:
        if any(part in SKIP_DIRS for part in path.relative_to(root if root.is_dir() else root.parent).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if "oacc-scan: allow" in line:
                continue
            for name in find_secrets(line):
                if allow and name in allow:
                    continue
                rel = path.relative_to(root) if root.is_dir() else path.name
                findings.append((str(rel), n, name))
    return findings
