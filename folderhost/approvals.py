"""Approval gate for the routes that can do real damage.

``/exec`` and the read routes run on the token alone.  The routes that start
something persistent or destroy something - ``/spawn`` and ``/delete`` by
default - can be made to wait for a human click first, from the widget at
``/ui``.

The shape of a decision, in order:

1. approvals off, or the route is not in ``FOLDERHOST_APPROVE_ROUTES`` -> run.
2. the command matches ``FOLDERHOST_DENY_CMDS``                     -> refuse.
3. the command matches ``FOLDERHOST_APPROVE_CMDS``                   -> run.
4. otherwise a pending request appears in the widget and the caller waits up
   to ``FOLDERHOST_APPROVAL_TIMEOUT``.  Allow runs it, deny refuses it, and if
   nobody clicks the ``FOLDERHOST_APPROVAL_DEFAULT`` decides - ``deny`` unless
   you change it.

Only an address in ``FOLDERHOST_APPROVAL_IPS`` may click; an empty list means
anyone holding the token may.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from dataclasses import dataclass, field

from .security import ip_allowed


class Denied(RuntimeError):
    """Raised when a request is refused, by rule, by a click, or by timeout."""


@dataclass
class Approval:
    id: str
    route: str
    summary: str
    ip: str
    cmd: str
    created_at: float
    timeout_s: int
    agent: str = "owner"
    event: asyncio.Event = field(default_factory=asyncio.Event)
    allow: bool | None = None
    applied: bool = False
    decided_by: str | None = None

    @property
    def expires_in(self) -> int:
        left = self.created_at + self.timeout_s - time.time()
        return max(0, int(round(left)))

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "route": self.route,
            "summary": self.summary,
            "ip": self.ip,
            "agent": self.agent,
            "created_at": self.created_at,
            "age_s": round(time.time() - self.created_at, 1),
            "expires_in_s": self.expires_in,
        }


def _compile(patterns) -> list[re.Pattern]:
    out: list[re.Pattern] = []
    for raw in patterns or ():
        try:
            out.append(re.compile(str(raw), re.IGNORECASE))
        except re.error:
            continue          # a broken pattern must never widen access
    return out


class ApprovalQueue:
    """Pending decisions, and the rules that decide which requests need one."""

    def __init__(self, enabled: bool = True, routes=("spawn", "delete"),
                 timeout_s: int = 120, default: str = "deny",
                 allow_cmds=(), deny_cmds=(), allowed_ips=()) -> None:
        self.enabled = bool(enabled)
        self.routes = tuple(r.strip().lower() for r in routes if str(r).strip())
        self.timeout_s = max(1, int(timeout_s))
        self.default = "allow" if str(default).lower() == "allow" else "deny"
        self.allow_cmds = _compile(allow_cmds)
        self.deny_cmds = _compile(deny_cmds)
        self.allowed_ips = tuple(allowed_ips or ())
        self._pending: dict[str, Approval] = {}

    # ------------------------------------------------------------------ rules
    def guards(self, route: str) -> bool:
        return self.enabled and route.lower() in self.routes

    def _matches(self, patterns, cmd: str) -> bool:
        return bool(cmd) and any(p.search(cmd) for p in patterns)

    def may_decide(self, ip: str) -> bool:
        return ip_allowed(self.allowed_ips, ip)

    def rules(self) -> dict:
        return {
            "enabled": self.enabled,
            "approve_routes": list(self.routes),
            "timeout_s": self.timeout_s,
            "default": self.default,
            "allow_cmds": [p.pattern for p in self.allow_cmds],
            "deny_cmds": [p.pattern for p in self.deny_cmds],
            "allowed_ips": list(self.allowed_ips),
        }

    # ------------------------------------------------------------------ gate
    async def gate(self, route: str, summary: str, ip: str, cmd: str = "",
                   agent: str = "owner") -> dict | None:
        """Return None to let the request through, or the decision that allowed it.

        Raises :class:`Denied` when the request must not run.
        """
        if not self.guards(route):
            return None
        if self._matches(self.deny_cmds, cmd):
            raise Denied(f"{route} refused: the command matches FOLDERHOST_DENY_CMDS")
        if self._matches(self.allow_cmds, cmd):
            return {"id": None, "route": route, "auto": "allow_cmds", "allow": True}

        approval = Approval(
            id=secrets.token_hex(4),
            route=route,
            summary=summary[:400],
            ip=ip,
            cmd=cmd,
            created_at=time.time(),
            timeout_s=self.timeout_s,
            agent=agent,
        )
        self._pending[approval.id] = approval
        try:
            try:
                await asyncio.wait_for(approval.event.wait(), timeout=self.timeout_s)
            except asyncio.TimeoutError:
                if self.default == "allow":
                    approval.allow = True
                    approval.decided_by = "timeout"
                    return approval.as_dict() | {"allow": True,
                                                 "auto": "timeout_allow"}
                raise Denied(
                    f"{route} refused: nobody approved it within {self.timeout_s}s "
                    "(FOLDERHOST_APPROVAL_TIMEOUT)"
                ) from None
            if not approval.allow:
                raise Denied(
                    f"{route} refused: denied in the folderhost widget"
                )
            return approval.as_dict() | {"allow": True, "auto": "click",
                                         "decided_by": approval.decided_by}
        finally:
            self._pending.pop(approval.id, None)

    # ---------------------------------------------------------------- decide
    def decide(self, approval_id: str, allow: bool, ip: str = "unknown") -> bool:
        approval = self._pending.get(approval_id)
        if approval is None or approval.event.is_set():
            return False
        if not self.may_decide(ip):
            return False
        approval.allow = bool(allow)
        approval.decided_by = ip
        approval.event.set()
        return True

    def requester(self, approval_id: str) -> str | None:
        approval = self._pending.get(approval_id)
        return approval.agent if approval else None

    def pending(self) -> list[dict]:
        now = time.time()
        return [a.as_dict() for a in sorted(self._pending.values(),
                                            key=lambda a: a.created_at)
                if now - a.created_at <= a.timeout_s]

    def clear(self) -> None:
        for approval in list(self._pending.values()):
            if not approval.event.is_set():
                approval.allow = False
                approval.event.set()
        self._pending.clear()
