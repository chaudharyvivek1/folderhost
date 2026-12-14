"""A small OAuth 2.0 token endpoint, for clients that only speak OAuth.

MCP clients increasingly expect to obtain a bearer token rather than be handed
one.  This issues short-lived tokens to pre-registered clients using the
**client credentials** grant - the only grant that makes sense for a machine
talking to a machine.

The **authorization code + PKCE** grant lives in :mod:`folderhost.mcp_auth`:
it needs a consent step, so it is its own module.  All it needs from here is
the ability to mint a token for a client that has already proved itself by
some means other than its secret, which is :meth:`OAuthIssuer.issue_for_client`.

What this is still not: a general authorisation server.  No dynamic client
registration, no refresh token, no revocation endpoint beyond ``POST /revoke``
for ``.env`` tokens.  A client id and secret are written into ``.env`` by the
operator, and that is the whole registration story.  Saying so is more useful
than pretending otherwise.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from .auth import Identity, ROLE_CAPABILITIES


@dataclass(frozen=True)
class Client:
    client_id: str
    secret_hash: str
    role: str


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class OAuthIssuer:
    """Issues and checks bearer tokens for registered clients."""

    def __init__(self, clients=(), ttl_s: int = 3600, enabled: bool = True) -> None:
        self.enabled = bool(enabled)
        # A one-second floor, not sixty: a test and a debugging session
        # both want a token that dies while they watch it.
        self.ttl_s = max(1, int(ttl_s))
        self._clients: dict[str, Client] = {}
        self._tokens: dict[str, tuple[Identity, float]] = {}
        self._lock = threading.RLock()
        for raw in clients or ():
            parsed = self._parse(raw)
            if parsed:
                self._clients[parsed.client_id] = parsed

    @staticmethod
    def _parse(raw: str) -> Client | None:
        """``id:secret[:role]``.  A two-part entry is a developer."""
        parts = str(raw).split(":")
        if len(parts) < 2:
            return None
        client_id, secret = parts[0].strip(), parts[1].strip()
        role = (parts[2].strip() if len(parts) > 2 else "developer") or "developer"
        if not client_id or not secret or role not in ROLE_CAPABILITIES:
            return None
        return Client(client_id=client_id, secret_hash=_hash(secret), role=role)

    @property
    def clients(self) -> list[str]:
        return sorted(self._clients)

    # ------------------------------------------------------------------ issue
    def client(self, client_id: str) -> Client | None:
        """The registration for a client id, or None.  Never the secret."""
        return self._clients.get(str(client_id))

    @property
    def roles(self) -> dict[str, str]:
        """client id -> role, for a consent screen that names what it grants."""
        return {cid: c.role for cid, c in sorted(self._clients.items())}

    def issue(self, client_id: str, client_secret: str) -> dict | None:
        """Return a token response, or None when the client is not valid."""
        client = self._clients.get(client_id)
        if not self.enabled or client is None or not client_secret:
            return None
        if not hmac.compare_digest(client.secret_hash, _hash(client_secret)):
            return None
        return self._mint(client)

    def issue_for_client(self, client_id: str) -> dict | None:
        """Mint a token for a registered client that proved itself another way.

        This is the door the authorization-code grant comes in by: the human
        click *is* the authentication, so no secret is involved.  It returns
        exactly what :meth:`issue` returns, so a client cannot tell the two
        grants apart once it holds a token.  An unregistered client, or a
        server with no clients configured, still gets None - a click cannot
        invent a registration.
        """
        client = self._clients.get(str(client_id))
        if not self.enabled or client is None:
            return None
        return self._mint(client)

    def _mint(self, client: Client) -> dict:
        client_id = client.client_id
        token = "fh_" + secrets.token_urlsafe(24)
        identity = Identity(
            name=client_id,
            role=client.role,
            issued_at=time.time(),
            expires_at=time.time() + self.ttl_s,
        )
        with self._lock:
            self._prune()
            self._tokens[token] = (identity, time.time() + self.ttl_s)
        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": self.ttl_s,
            "scope": client.role,
        }

    # ----------------------------------------------------------------- verify
    def resolve(self, token: str | None) -> Identity | None:
        if not self.enabled or not token:
            return None
        with self._lock:
            self._prune()
            entry = self._tokens.get(token)
            return entry[0] if entry else None

    def revoke_client(self, client_id: str) -> int:
        """Drop every token issued to one client.  Returns how many."""
        with self._lock:
            doomed = [t for t, (ident, _) in self._tokens.items()
                      if ident.name == client_id]
            for token in doomed:
                self._tokens.pop(token, None)
            return len(doomed)

    def _prune(self) -> None:
        now = time.time()
        for token in [t for t, (_, exp) in self._tokens.items() if exp <= now]:
            self._tokens.pop(token, None)

    def metadata(self, issuer: str, authorization_code: bool = False) -> dict:
        """The subset of RFC 8414 a client actually needs.

        ``authorization_code=True`` adds what the PKCE flow advertises - an
        authorisation endpoint, the ``code`` response type and S256 - and is
        what a deployment with the flow switched on should publish.  The
        default stays client-credentials-only, because advertising an endpoint
        that is switched off is worse than advertising nothing.
        """
        base = issuer.rstrip("/")
        body = {
            "issuer": issuer,
            "token_endpoint": f"{base}/oauth/token",
            "grant_types_supported": ["client_credentials"],
            "token_endpoint_auth_methods_supported": ["client_secret_post"],
            "response_types_supported": [],
            "scopes_supported": sorted(ROLE_CAPABILITIES),
        }
        if authorization_code:
            body["grant_types_supported"] = ["client_credentials", "authorization_code"]
            body["response_types_supported"] = ["code"]
            body["authorization_endpoint"] = f"{base}/oauth/authorize"
            body["code_challenge_methods_supported"] = ["S256"]
            body["token_endpoint_auth_methods_supported"] = ["client_secret_post", "none"]
        return body
