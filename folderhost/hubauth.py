"""Who is calling the hub, and what they may do with it.

Before this, one token did everything: register a device, remove every device,
and forward a request.  An agent that only needed to send a request could point
a device at any address it liked, which turned the hub into a proxy for whoever
held the token.

Now the hub has identities, each with capabilities:

===========================  =====================================================
``register`` / ``remove``    change the device list - the administrative act
``list``                     see devices and their health
``route``                    forward a request to a device
``read`` / ``write`` /       what kind of device route may be called
``exec`` / ``admin``
===========================  =====================================================

A request is allowed only if the identity has ``route`` **and** the capability
the target route requires.  An unknown route is refused: the map is closed, so a
new device route cannot become reachable by accident.

The intersection rule holds by construction: the hub decides what it will
forward, and the device decides what it will do, using its own token, roles and
workspace ceilings.  Neither can widen the other.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

#: What an identity may do.
CAPABILITIES = ("register", "remove", "list", "route",
                "read", "write", "exec", "admin")

ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    # everything, including changing the device list
    "admin": frozenset(CAPABILITIES),
    # every kind of request, no changes to the device list
    "operator": frozenset({"list", "route", "read", "write", "exec"}),
    # forward requests and read; no listing of the fleet
    "agent": frozenset({"route", "read", "write", "exec"}),
    # look, do not touch
    "observer": frozenset({"list", "route", "read"}),
}

#: Device route -> the capability it needs.  Anything absent is refused.
HUB_ROUTE_CAPABILITY: dict[str, str] = {
    "/read": "read", "/list": "read", "/stat": "read", "/search": "read",
    "/workspaces": "read", "/info": "read", "/healthz": "read",
    "/tools": "read", "/quota": "read", "/orphans": "read", "/backups": "read",
    "/write": "write", "/patch": "write", "/mkdir": "write", "/move": "write",
    "/delete": "write", "/restore": "write", "/trash": "write",
    "/purge": "write", "/history": "write", "/revert": "write",
    "/lock": "write", "/unlock": "write", "/locks": "write",
    "/exec": "exec", "/spawn": "exec", "/processes": "exec", "/kill": "exec",
    "/logs": "exec", "/running": "exec", "/jobs": "exec", "/jobs/list": "exec",
    "/jobs/claim": "exec", "/jobs/complete": "exec", "/jobs/fail": "exec",
    "/jobs/release": "exec",
    "/tokens": "admin", "/revoke": "admin", "/approvals": "admin",
    "/decide": "admin", "/backup": "admin", "/backup/delete": "admin",
    "/selftest": "admin", "/mcp": "admin",
}


class HubAuthError(ValueError):
    pass


@dataclass(frozen=True)
class HubIdentity:
    name: str
    role: str
    capabilities: frozenset[str]

    def can(self, capability: str) -> bool:
        return capability in self.capabilities

    def may_call(self, route: str) -> bool:
        """Whether this identity may forward ``route`` to a device."""
        if not self.can("route"):
            return False
        needed = HUB_ROUTE_CAPABILITY.get(route.rstrip("/") or "/")
        if needed is None:
            return False                    # closed by default
        return self.can(needed)

    def as_dict(self) -> dict:
        return {"name": self.name, "role": self.role,
                "capabilities": sorted(self.capabilities)}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class HubIdentities:
    """The tokens the hub accepts, and what each may do."""

    def __init__(self, entries: list[tuple[str, str, str]]) -> None:
        self._by_digest: dict[str, HubIdentity] = {}
        for name, token, role in entries:
            name, token, role = (name or "").strip(), (token or "").strip(), (role or "").strip()
            if not name or not token:
                raise HubAuthError("a hub identity needs a name and a token")
            if role not in ROLE_CAPABILITIES:
                raise HubAuthError(
                    f"{name}: unknown role {role!r} (have: {', '.join(sorted(ROLE_CAPABILITIES))})")
            self._by_digest[_digest(token)] = HubIdentity(
                name=name, role=role, capabilities=ROLE_CAPABILITIES[role])
        if not self._by_digest:
            raise HubAuthError("the hub needs at least one token (FOLDERHOST_HUB_TOKEN)")

    @classmethod
    def from_env(cls, env: dict[str, str]) -> "HubIdentities":
        entries: list[tuple[str, str, str]] = []
        admin = (env.get("FOLDERHOST_HUB_TOKEN") or "").strip()
        if admin:
            entries.append(("admin", admin, "admin"))
        agent = (env.get("FOLDERHOST_HUB_AGENT_TOKEN") or "").strip()
        if agent:
            if agent == admin:
                raise HubAuthError(
                    "FOLDERHOST_HUB_AGENT_TOKEN must differ from FOLDERHOST_HUB_TOKEN: "
                    "an agent token that can administer the fleet is not a separate "
                    "credential")
            entries.append(("agent", agent, "agent"))
        for raw in (env.get("FOLDERHOST_HUB_TOKENS") or "").split(","):
            raw = raw.strip()
            if not raw:
                continue
            parts = raw.split(":")
            if len(parts) != 3:
                raise HubAuthError(
                    f"FOLDERHOST_HUB_TOKENS entry {raw!r} must be name:token:role")
            entries.append((parts[0], parts[1], parts[2]))
        if not entries:
            raise HubAuthError(
                "no hub token: set FOLDERHOST_HUB_TOKEN (and optionally "
                "FOLDERHOST_HUB_AGENT_TOKEN for agent-only access)")
        return cls(entries)

    def resolve(self, presented: str | None) -> HubIdentity | None:
        if not presented:
            return None
        digest = _digest(presented)
        # Compare against every stored digest without short-circuiting, so the
        # answer does not depend on which entry matched.
        found: HubIdentity | None = None
        for stored, identity in self._by_digest.items():
            if hmac.compare_digest(stored, digest):
                found = identity
        return found

    @property
    def names(self) -> list[str]:
        return sorted(i.name for i in self._by_digest.values())

    def __len__(self) -> int:
        return len(self._by_digest)
