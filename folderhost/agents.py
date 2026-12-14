"""Advisory locks, and the identity of the caller.

Two agents pointed at one folder used to be indistinguishable: one token, no
names, and `/write` silently overwrote whatever the other agent had just
written.  This module adds the two missing pieces.

Tokens and roles live in :mod:`folderhost.auth`; this module keeps the
identity of the request in flight, and the locks.
* **Locks.** A short lease on a path so two agents do not run ``npm install``
  on the same tree at once.  A lock on a folder covers everything under it,
  locks expire on their own, and a lock is advisory: it stops a *polite* caller,
  which is exactly what an agent is when it can see the refusal.
"""

from __future__ import annotations

import contextvars
import json
import os
from pathlib import Path
import threading
import time
from dataclasses import dataclass

#: The identity behind the token used for the request in flight.  A contextvar
#: so the audit log can stamp every record without threading a parameter
#: through forty call sites.
CURRENT_AGENT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "folderhost_agent", default=None
)


class Locked(RuntimeError):
    """Raised when someone else holds the lock for a path."""


@dataclass
class Lock:
    path: str
    agent: str
    note: str
    created_at: float
    ttl_s: int

    @property
    def expires_in(self) -> int:
        return max(0, int(round(self.created_at + self.ttl_s - time.time())))

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "agent": self.agent,
            "note": self.note,
            "created_at": self.created_at,
            "expires_in_s": self.expires_in,
            "ttl_s": self.ttl_s,
        }


def _covers(lock_path: str, path: str) -> bool:
    """True when a lock on ``lock_path`` covers ``path`` (folders cover children)."""
    if lock_path in ("", "."):
        return True
    return path == lock_path or path.startswith(lock_path.rstrip("/") + "/")


class LockTable:
    """Short leases on paths, with a TTL so a crashed agent cannot wedge a tree."""

    def __init__(self, ttl_s: int = 300, enabled: bool = True,
                 path: "Path | None" = None) -> None:
        self.default_ttl = max(1, int(ttl_s))
        self.enabled = bool(enabled)
        #: Where leases are written, so a restart does not silently free them.
        self.path = Path(path) if path else None
        self._locks: dict[str, Lock] = {}
        self._lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        for entry in raw.get("locks", []) if isinstance(raw, dict) else []:
            try:
                lock = Lock(path=str(entry["path"]), agent=str(entry["agent"]),
                            note=str(entry.get("note") or ""),
                            created_at=float(entry["created_at"]),
                            ttl_s=int(entry["ttl_s"]))
            except (KeyError, TypeError, ValueError):
                continue
            if now <= lock.created_at + lock.ttl_s:      # expired ones stay dead
                self._locks[lock.path] = lock

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"locks": [
            {"path": l.path, "agent": l.agent, "note": l.note,
             "created_at": l.created_at, "ttl_s": l.ttl_s}
            for l in self._locks.values()
        ]}
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, self.path)

    def _prune(self) -> None:
        now = time.time()
        for path in [p for p, l in self._locks.items()
                     if now > l.created_at + l.ttl_s]:
            self._locks.pop(path, None)

    def holder(self, path: str) -> Lock | None:
        with self._lock:
            self._prune()
            for lock in self._locks.values():
                if _covers(lock.path, path):
                    return lock
            return None

    def check(self, path: str, agent: str) -> None:
        """Raise :class:`Locked` when another agent holds a covering lock."""
        if not self.enabled:
            return
        lock = self.holder(path)
        if lock and lock.agent != agent:
            raise Locked(
                f"{path} is locked by {lock.agent} for another "
                f"{lock.expires_in}s ({lock.note or 'no note'})"
            )

    def acquire(self, path: str, agent: str, ttl_s: int | None = None,
                note: str = "") -> Lock:
        with self._lock:
            self._prune()
            existing = self.holder(path)
            if existing and existing.agent != agent:
                raise Locked(
                    f"{path} is already locked by {existing.agent} for another "
                    f"{existing.expires_in}s"
                )
            ttl = max(1, int(ttl_s or self.default_ttl))
            lock = Lock(path=path, agent=agent, note=note[:120],
                        created_at=time.time(), ttl_s=ttl)
            # Replacing a lock the same agent already holds on this exact path
            # is a refresh, not a conflict.
            self._locks[path] = lock
            self._save()
            return lock

    def release(self, path: str, agent: str) -> bool:
        with self._lock:
            self._prune()
            lock = self._locks.get(path)
            if lock is None:
                # Also allow releasing a covering folder lock you own.
                for candidate in self._locks.values():
                    if candidate.agent == agent and _covers(candidate.path, path):
                        self._locks.pop(candidate.path, None)
                        self._save()
                        return True
                return False
            if lock.agent != agent:
                return False
            self._locks.pop(path, None)
            self._save()
            return True

    def list(self) -> list[dict]:
        with self._lock:
            self._prune()
            return [l.as_dict() for l in
                    sorted(self._locks.values(), key=lambda l: l.path)]
