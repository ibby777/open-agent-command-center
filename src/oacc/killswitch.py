"""Emergency controls: pause / resume / stop-all / security stop.

Enforced at the execution layer: the guard calls `check()` before every action and mission claiming
refuses work while halted. A STOP file is written next to the database flag so a stop stays visible
even if the database is unavailable, and so an external supervisor can react to it.
"""
from __future__ import annotations

from pathlib import Path

from . import audit
from .db import iso, notify, tx, utcnow
from .errors import Halted, PolicyDenied

GLOBAL = "global"


class KillSwitch:
    def __init__(self, conn, stop_file: Path, owner: str, can_pause: set[str], can_security_stop: set[str]):
        self.conn = conn
        self.stop_file = Path(stop_file)
        self.owner = owner
        self.can_pause = set(can_pause)
        self.can_security_stop = set(can_security_stop)

    # ---------- queries ----------
    def state(self, key: str = GLOBAL) -> dict:
        row = self.conn.execute("SELECT * FROM control WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else {"key": key, "state": "running"}

    def check(self, department: str | None = None) -> None:
        if self.stop_file.exists():
            raise Halted(f"STOP file present ({self.stop_file}); all operations halted")
        g = self.state()
        if g["state"] != "running":
            raise Halted(f"organization {g['state']} by {g['set_by']}: {g.get('reason') or ''}".strip())
        if department:
            d = self.state(f"department:{department}")
            if d["state"] != "running":
                raise Halted(f"department {department} {d['state']} by {d['set_by']}")

    def is_running(self, department: str | None = None) -> bool:
        try:
            self.check(department)
            return True
        except Halted:
            return False

    # ---------- commands ----------
    def _set(self, key, state, by, reason, kind):
        self.conn.execute(
            "INSERT INTO control(key, state, set_by, reason, kind, ts) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET state=excluded.state, set_by=excluded.set_by, "
            "reason=excluded.reason, kind=excluded.kind, ts=excluded.ts",
            (key, state, by, reason, kind, iso(utcnow())))

    def pause(self, by: str, reason: str, department: str | None = None) -> None:
        if by != self.owner and by not in self.can_pause:
            raise PolicyDenied(f"{by} may not pause operations")
        key = f"department:{department}" if department else GLOBAL
        with tx(self.conn):
            if self.state(key)["state"] == "stopped":
                return  # never downgrade a stop to a pause
            self._set(key, "paused", by, reason, "pause")
            notify(self.conn, "warning", "owner", f"PAUSED {key} by {by}: {reason}")
        audit.log(self.conn, by, "pause", scope=key, reason=reason)

    def security_stop(self, by: str, reason: str) -> None:
        if by != self.owner and by not in self.can_security_stop:
            raise PolicyDenied(f"{by} may not trigger a security stop")
        self._halt(by, reason, "security_stop")

    def stopall(self, by: str, reason: str) -> None:
        if by != self.owner:
            raise PolicyDenied("stop-all is reserved for the owner")
        self._halt(by, reason, "stopall")

    def _halt(self, by, reason, kind):
        self.stop_file.parent.mkdir(parents=True, exist_ok=True)
        self.stop_file.write_text(f"{kind} by {by} at {iso(utcnow())}: {reason}\n")
        with tx(self.conn):
            self._set(GLOBAL, "stopped", by, reason, kind)
            notify(self.conn, "critical", "owner", f"{kind.upper()} by {by}: {reason}")
        audit.log(self.conn, by, kind, reason=reason)

    def resume(self, by: str, department: str | None = None) -> None:
        key = f"department:{department}" if department else GLOBAL
        current = self.state(key)
        stop_file = key == GLOBAL and self.stop_file.exists()
        if current["state"] == "running" and not stop_file:
            return
        if current["state"] == "stopped" or stop_file:
            if by != self.owner:
                raise PolicyDenied("after a stop, only the owner can resume")
        elif by != self.owner and by not in self.can_pause:
            raise PolicyDenied(f"{by} may not resume operations")
        with tx(self.conn):
            self._set(key, "running", by, None, "resume")
            notify(self.conn, "info", "owner", f"RESUMED {key} by {by}")
        if stop_file:
            self.stop_file.unlink()
        audit.log(self.conn, by, "resume", scope=key)
