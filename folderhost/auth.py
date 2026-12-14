"""What a caller is allowed to do, not merely whether it may call at all.

A single token used to mean "everything": whoever held it could read, write,
run a shell and delete the tree.  That is fine for one agent working alone and
wrong the moment two are pointed at the same folder, because a reviewer that
only needs to look should not be able to ``rm -rf`` the thing it is reviewing.

So the token stops being the authority and becomes the credential.  Each token
now resolves to an :class:`Identity` carrying a role, and the role decides the
capabilities.  The two are kept apart on purpose: :class:`TokenBook` only knows
how to answer "who is this", and :class:`Identity` only knows "may I".  Call
sites ask the identity, so a check cannot be forgotten by whoever forgot to
consult the token book.

Roles are ordered by trust rather than by feature count, and only ``owner``
holds ``approve``: the capability to sign off a gated action is what makes the
gate worth anything, so it is not handed to the role that writes the code.
"""

from __future__ import annotations

import hmac
import time
from dataclasses import dataclass

#: Every capability the API can gate on.  A closed set, so a typo in a call
#: site is a false answer rather than a silent grant.
#: Which capability each route needs.  Kept here, next to the roles, so the
#: policy is in one file; the API imports it and enforces it in one place.
ROUTE_CAPABILITY = {
    "/read": "read", "/list": "read", "/search": "read", "/stat": "read",
    "/info": "read", "/locks": "read", "/trash": "read", "/history": "read",
    "/approvals": "read", "/workspaces": "read", "/audit": "approve", "/tools": "read", "/tool": "read",
    "/jobs": "exec", "/jobs/claim": "exec", "/jobs/complete": "exec",
    "/jobs/fail": "exec", "/jobs/release": "exec", "/jobs/list": "read",
    "/uploads": "write", "/uploads/chunk": "write",
    "/uploads/finish": "write", "/uploads/abort": "write",
    "/uploads/stat": "read", "/uploads/pending": "read", "/orphans": "read", "/backups": "read",
    "/quota": "read", "/backup": "exec", "/backup/delete": "delete",
    "/write": "write", "/patch": "write", "/mkdir": "write", "/move": "write",
    "/lock": "write", "/unlock": "write", "/revert": "write",
    "/exec": "exec",
    "/running": "process", "/spawn": "process", "/processes": "process", "/kill": "process",
    "/logs": "process",
    "/delete": "delete", "/restore": "delete", "/purge": "delete",
    "/decide": "approve", "/revoke": "approve", "/tokens": "read",
}

CAPABILITIES = frozenset({"read", "write", "exec", "process", "delete", "approve"})

#: What each role may do.  ``developer`` deliberately cannot delete: an agent
#: editing a tree has no business removing parts of it, and a delete is the one
#: action that cannot be reviewed after the fact.
ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "developer": frozenset({"read", "write", "exec", "process"}),
    "operator": frozenset({"read", "write", "exec", "process", "delete"}),
    "owner": CAPABILITIES,
}

#: The role a named token gets when it is written as ``name:token`` with no
#: third field.  Narrower than it used to be - a named token was previously
#: as good as the owner token, which meant the first agent to be added for the
#: sake of the audit log also gained delete rights.
DEFAULT_ROLE = "developer"

#: Names are trimmed to this length; longer ones are refused rather than cut,
#: so an entry cannot silently become a different name than the one written.
MAX_NAME = 32


class PermissionDenied(Exception):
    """Raised when an identity lacks the capability an action needs."""


@dataclass(frozen=True, eq=False)
class Identity:
    """A resolved caller: a name, a role, and the capabilities that follow."""

    name: str
    role: str
    issued_at: float = 0.0
    expires_at: float | None = None

    @property
    def expires_in(self) -> int | None:
        """Seconds left, or None when the token never expires."""
        if self.expires_at is None:
            return None
        return max(0, int(round(self.expires_at - time.time())))

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at

    # Two identities are the same principal when the name and the role match;
    # the timestamps are bookkeeping, not identity.
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Identity):
            return NotImplemented
        return (self.name, self.role) == (other.name, other.role)

    def __hash__(self) -> int:
        return hash((self.name, self.role))

    @property
    def capabilities(self) -> frozenset[str]:
        # An unknown role yields nothing rather than everything.  Identity is
        # constructible by hand, so the fail-closed branch is reachable.
        return ROLE_CAPABILITIES.get(self.role, frozenset())

    def can(self, capability: str) -> bool:
        return capability in self.capabilities

    def require(self, capability: str) -> None:
        """Raise :class:`PermissionDenied` unless this identity may act."""
        if not self.can(capability):
            raise PermissionDenied(f"{self.name} ({self.role}) cannot {capability}")

    def as_dict(self) -> dict:
        # Sorted so the shape is stable across runs; a set's order is not.
        return {
            "name": self.name,
            "role": self.role,
            "capabilities": sorted(self.capabilities),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "expires_in_s": self.expires_in,
        }


def _parse(raw: str) -> tuple[str, str, str] | None:
    """Split one ``name:token[:role]`` entry, or None when it is malformed.

    The role is taken from the right, so a name may in principle carry a colon;
    such a name is refused anyway (below) because the resulting audit records
    would be ambiguous to read.
    """
    parts = str(raw).split(":")
    if len(parts) < 2:
        return None
    if len(parts) == 2:
        name, token, role = parts[0], parts[1], DEFAULT_ROLE
    else:
        name, token, role = ":".join(parts[:-2]), parts[-2], parts[-1]
    name, token, role = name.strip(), token.strip(), role.strip()

    if not name or not token:
        return None
    # A colon in a name means the entry was probably written with a stray
    # separator; guessing which side is the name would be worse than skipping.
    if ":" in name or len(name) > MAX_NAME:
        return None
    if role not in ROLE_CAPABILITIES:
        return None
    return name, token, role


class TokenBook:
    """Maps a presented token to an :class:`Identity`, in constant time.

    ``default_token`` is the single-token deployment and is always the owner.
    ``named`` holds the ``FOLDERHOST_TOKENS`` entries, already split on commas.
    """

    def __init__(self, default_token: str | None = None, named=(),
                 ttl_s: int | None = None) -> None:
        #: Every token is issued when the server starts.  With a ttl, a leaked
        #: token stops working on its own - the cheapest revocation there is.
        self.issued_at = time.time()
        self.ttl_s = int(ttl_s) if ttl_s else None
        self._revoked: set[str] = set()
        # name -> (token, role), which also makes "last entry for a name wins"
        # fall out of assignment.  Duplicates are a config mistake, but the
        # later line is the one someone edited most recently, so it wins.
        table: dict[str, tuple[str, str]] = {}
        if default_token and str(default_token).strip():
            table["owner"] = (str(default_token).strip(), "owner")
        for raw in named or ():
            parsed = _parse(raw)
            if parsed is None:
                continue
            name, token, role = parsed
            table[name] = (token, role)
        self._entries: list[tuple[str, str, str]] = [
            (token, name, role) for name, (token, role) in table.items()
        ]

    def resolve(self, presented: str | None) -> Identity | None:
        """Return the identity for a token, or None.  Never short-circuits.

        Every entry is compared and the last match is kept, so the time taken
        says nothing about how far down the list a token got - otherwise a
        wrong token's timing would leak the position, and eventually the shape,
        of the right one.
        """
        if not presented:
            return None
        try:
            candidate = presented.encode("utf-8")
        except UnicodeEncodeError:  # lone surrogates from a malformed header
            return None
        found: Identity | None = None
        for token, name, role in self._entries:
            if hmac.compare_digest(token.encode("utf-8"), candidate):
                found = Identity(
                    name=name,
                    role=role,
                    issued_at=self.issued_at,
                    expires_at=(self.issued_at + self.ttl_s) if self.ttl_s else None,
                )
        if found is None:
            return None
        if found.name in self._revoked or found.expired:
            return None
        return found

    def revoke(self, name: str) -> bool:
        """Revoke a named token immediately, without a restart.

        The entry stays in the book; ``resolve`` refuses it from now on.  That
        is deliberate - re-adding the same name would otherwise resurrect a
        credential somebody meant to kill.
        """
        if not any(n == name for _, n, _ in self._entries):
            return False
        self._revoked.add(name)
        return True

    def restore(self, name: str) -> bool:
        if name not in self._revoked:
            return False
        self._revoked.discard(name)
        return True

    @property
    def revoked(self) -> list[str]:
        return sorted(self._revoked)

    def identities(self) -> list[dict]:
        """Every identity as a dict.  Tokens are never included."""
        return [Identity(name=name, role=role).as_dict()
                for _, name, role in sorted(self._entries, key=lambda e: e[1])]

    def by_name(self, name: str) -> Identity | None:
        for _, entry_name, role in self._entries:
            if entry_name == name:
                return Identity(name=entry_name, role=role)
        return None
