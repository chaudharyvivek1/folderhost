"""Authorization code + PKCE, for MCP clients that will not send a secret.

The client-credentials grant in :mod:`folderhost.oauth` is the right answer for
a machine talking to a machine.  It is the wrong answer for the class of MCP
client that treats a bearer token as something a *human* authorises: those
clients implement RFC 6749 §4.1 with RFC 7636 PKCE and nothing else, and a
token endpoint that only speaks ``client_credentials`` leaves them with no way
in.

So this module is the missing half: an authorisation endpoint, a consent step,
a single-use code, and an exchange that hands back exactly the token
:meth:`folderhost.oauth.OAuthIssuer.issue` would have handed back.

What it is not:

- Not a general authorisation server.  Clients are still written into ``.env``
  by the operator; there is no dynamic client registration, no refresh token
  and no consent UI of its own.
- Not a place to store secrets.  Codes are held in memory, keyed by their
  SHA-256, and nothing here writes a code, verifier or token to a log or into
  an error message.

The consent step is injected rather than implemented.  ``request_approval`` is
a callable taking a human-readable summary and returning ``True`` to approve;
folderhost passes one that goes through the existing approvals queue, so a
click in the widget is what authorises a token.  Nothing in this module
imports the API, and it can be tested with ``lambda summary: True``.

    server = AuthorizationServer(issuer, request_approval=queue_asks_a_human,
                                redirect_uris=["https://client.example/cb"])
    url = await server.authorize(request.query_params)   # 302 here
    token = server.exchange(code, verifier, redirect_uri, client_id)

Error codes, and exactly what raises each one:

======================================  ======================================
``unsupported_response_type``           ``response_type`` is anything but
                                        ``code``.
``invalid_request``                     a missing or unusable parameter:
                                        ``client_id`` unknown or absent,
                                        ``redirect_uri`` absent or not
                                        registered, ``state`` absent,
                                        ``code_challenge`` absent,
                                        ``code_challenge_method`` anything but
                                        ``S256``, ``code`` or ``code_verifier``
                                        absent at exchange.
``invalid_grant``                       the code is unknown, expired, already
                                        used, was issued to another
                                        ``redirect_uri`` or ``client_id``, or
                                        the verifier does not hash to the
                                        challenge.
``access_denied``                       the human said no, or there is no
                                        approval channel configured (503).
======================================  ======================================

``invalid_request`` carries the specific cause in ``error_description`` — the
code is the wire contract, the description is for the human reading it.  A bad
``code_challenge_method`` is reported as ``invalid_request``, which is what
RFC 7636 §4.4.1 requires; a distinct code would be ignored by clients that only
know the registered ones.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .oauth import OAuthIssuer

# --------------------------------------------------------------------------- #
# error codes
# --------------------------------------------------------------------------- #

INVALID_REQUEST = "invalid_request"
INVALID_GRANT = "invalid_grant"
UNSUPPORTED_RESPONSE_TYPE = "unsupported_response_type"
ACCESS_DENIED = "access_denied"

#: Every code this module can emit.  Documented in the module docstring.
ERROR_CODES: frozenset[str] = frozenset({
    INVALID_REQUEST, INVALID_GRANT, UNSUPPORTED_RESPONSE_TYPE, ACCESS_DENIED,
})

#: The only response type the authorisation endpoint serves.
SUPPORTED_RESPONSE_TYPES: tuple[str, ...] = ("code",)

#: The only PKCE method accepted.  ``plain`` is refused by name: it protects
#: nothing against an attacker who can read the authorisation request, which is
#: the attacker PKCE exists to stop.
SUPPORTED_CODE_CHALLENGE_METHODS: tuple[str, ...] = ("S256",)

#: How long an issued code lives.  Short enough that a stolen code is nearly
#: useless, long enough for one round trip to the token endpoint.
DEFAULT_CODE_TTL_S = 60.0


class AuthorizationError(Exception):
    """A refusal from the authorisation endpoint or the code exchange.

    ``error`` is the RFC 6749 code that goes on the wire; ``description`` says
    which check failed in words a human can act on.  Neither ever contains a
    code, a verifier, a challenge or a token — the values are compared, never
    quoted.
    """

    def __init__(self, error: str, description: str = "", status_code: int = 400) -> None:
        super().__init__(description or error)
        self.error = error
        self.description = description or error
        self.status_code = status_code

    #: Alias, because "code" is the name half the world uses for the OAuth
    #: error string and the other half for the authorisation code.
    @property
    def code(self) -> str:
        return self.error

    def as_dict(self) -> dict:
        return {"error": self.error, "error_description": self.description}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"AuthorizationError({self.error!r}, {self.description!r})"


def pkce_challenge(verifier: str) -> str:
    """``BASE64URL(SHA256(ASCII(verifier)))`` with the padding stripped."""
    digest = hashlib.sha256(str(verifier).encode("ascii", "strict")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class AuthorizationRequest:
    """A validated authorisation request.  Nothing here is a secret."""

    client_id: str
    redirect_uri: str
    state: str
    code_challenge: str
    code_challenge_method: str
    scope: str = ""
    role: str = ""

    def as_dict(self) -> dict:
        return {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "state": self.state,
            "code_challenge_method": self.code_challenge_method,
            "scope": self.scope,
            "role": self.role,
        }


@dataclass
class _Code:
    """One issued authorisation code, stored against its SHA-256."""

    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str
    created_at: float
    expires_at: float
    used: bool = False


def _hash_code(code: str) -> str:
    """Codes are looked up by digest, so a memory dump is not a code dump."""
    return hashlib.sha256(str(code).encode("utf-8")).hexdigest()


class AuthorizationServer:
    """Issues authorisation codes after a human click, and exchanges them.

    Thread-safe: the store is guarded by one lock and the clock is injectable,
    so a test can watch a code expire without sleeping.
    """

    def __init__(self, issuer: OAuthIssuer, request_approval: Callable[[str], Any] | None = None,
                 redirect_uris: Iterable[str] = (), enabled: bool = True,
                 code_ttl_s: float = DEFAULT_CODE_TTL_S,
                 clock: Callable[[], float] | None = None) -> None:
        self.issuer = issuer
        self.request_approval = request_approval
        self.enabled = bool(enabled)
        self.code_ttl_s = max(1.0, float(code_ttl_s))
        self._clock = clock or time.time
        self._redirects: dict[str, tuple[str, ...]] = {}
        self._codes: dict[str, _Code] = {}
        self._lock = threading.Lock()
        for raw in redirect_uris or ():
            self.register_redirect(str(raw))

    # ---------------------------------------------------------- registration
    def register_redirect(self, entry: str) -> None:
        """Register an allowed redirect URI.

        ``"https://client.example/cb"`` allows that URI for any registered
        client; ``"cursor-agent=https://a|https://b"`` binds the list to one
        client id, which is the shape to prefer when more than one client is
        configured.  An entry with no usable URI is ignored rather than
        registered as an empty allowlist.
        """
        entry = (entry or "").strip()
        if not entry:
            return
        if "=" in entry:
            client_id, _, raw = entry.partition("=")
            uris = tuple(u.strip() for u in raw.split("|") if u.strip())
            if client_id.strip() and uris:
                self._redirects[client_id.strip()] = uris
            return
        uris = tuple(u.strip() for u in entry.split("|") if u.strip())
        if uris:
            self._redirects["*"] = self._redirects.get("*", ()) + uris

    def redirect_uris(self, client_id: str) -> tuple[str, ...]:
        """Every redirect URI this client may use."""
        return (self._redirects.get("*", ())
                + self._redirects.get(client_id, ()))

    def redirect_allowed(self, client_id: str, redirect_uri: str) -> bool:
        """Exact match only.  A prefix match is how open redirects happen."""
        return any(redirect_uri == allowed
                   for allowed in self.redirect_uris(client_id))

    def client_known(self, client_id: str) -> bool:
        """A client exists when the operator registered it in ``.env``.

        The token has to come from :class:`OAuthIssuer` afterwards, so a client
        this server does not know would end up holding a code it cannot
        exchange.  Refusing at the start is the honest answer.
        """
        return self.issuer.client(client_id) is not None

    # ------------------------------------------------------------ validation
    def validate(self, params: Mapping[str, Any]) -> AuthorizationRequest:
        """Check an authorisation request and return it, or raise.

        Raises :class:`AuthorizationError` with the code from the module
        docstring's table.  Nothing is issued here: a validated request still
        has to be approved.
        """
        if not self.enabled:
            raise AuthorizationError(INVALID_REQUEST,
                                     "the authorization code flow is switched off",
                                     status_code=404)
        get = _reader(params)

        response_type = get("response_type")
        if response_type != "code":
            raise AuthorizationError(
                UNSUPPORTED_RESPONSE_TYPE,
                f"response_type must be code, not {response_type or '(absent)'}")

        client_id = get("client_id")
        if not client_id:
            raise AuthorizationError(INVALID_REQUEST, "client_id is required")
        if not self.client_known(client_id):
            raise AuthorizationError(INVALID_REQUEST, "client_id is not registered")

        redirect_uri = get("redirect_uri")
        if not redirect_uri:
            raise AuthorizationError(INVALID_REQUEST, "redirect_uri is required")
        if not self.redirect_allowed(client_id, redirect_uri):
            raise AuthorizationError(INVALID_REQUEST,
                                     "redirect_uri is not registered for this client")

        state = get("state")
        if not state:
            # Not required by RFC 6749, required by us: without it the client
            # cannot tell its own callback from a cross-site one, and every
            # client that implements PKCE properly sends it anyway.
            raise AuthorizationError(INVALID_REQUEST, "state is required")

        method = get("code_challenge_method")
        if not method:
            raise AuthorizationError(INVALID_REQUEST,
                                     "code_challenge_method is required")
        if method not in SUPPORTED_CODE_CHALLENGE_METHODS:
            raise AuthorizationError(
                INVALID_REQUEST,
                f"code_challenge_method must be S256, not {method}")

        challenge = get("code_challenge")
        if not challenge:
            raise AuthorizationError(INVALID_REQUEST, "code_challenge is required")

        client = self.issuer.client(client_id)
        role = client.role if client is not None else ""
        return AuthorizationRequest(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=challenge,
            code_challenge_method=method,
            scope=get("scope"),
            role=role,
        )

    def summary_for(self, request: AuthorizationRequest) -> str:
        """What the human is being asked to approve.

        Names the client, the role the token will carry and where the code goes
        — the three facts that make the click informed.  No secret appears,
        because there is none to show.
        """
        role = f" as {request.role}" if request.role else ""
        return (f"MCP client {request.client_id!r} asks for a token{role}, "
                f"delivered to {request.redirect_uri}")

    # -------------------------------------------------------------- approve
    async def authorize(self, params: Mapping[str, Any]) -> str:
        """Validate, ask a human, and return the redirect URL with the code.

        The returned URL is where the client's browser goes next.  The code in
        it is single-use and dies in ``code_ttl_s`` seconds; it is bound to the
        challenge and to the redirect URI, so it cannot be replayed elsewhere.
        """
        request = self.validate(params)
        if self.request_approval is None:
            # Fail closed.  A flow with no consent channel would be a flow that
            # hands out tokens to whoever asks.
            raise AuthorizationError(ACCESS_DENIED,
                                     "no approval channel is configured for this "
                                     "deployment", status_code=503)
        approved = self.request_approval(self.summary_for(request))
        if inspect.isawaitable(approved):
            approved = await approved
        if not approved:
            raise AuthorizationError(ACCESS_DENIED,
                                     "the request was not approved")

        code = self.issue_code(request)
        return _append_query(request.redirect_uri, {"code": code,
                                                    "state": request.state})

    def issue_code(self, request: AuthorizationRequest) -> str:
        """Mint a code for an already-approved request.  Returns the code."""
        code = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._prune()
            self._codes[_hash_code(code)] = _Code(
                client_id=request.client_id,
                redirect_uri=request.redirect_uri,
                code_challenge=request.code_challenge,
                code_challenge_method=request.code_challenge_method,
                created_at=now,
                expires_at=now + self.code_ttl_s,
            )
        return code

    def error_redirect(self, params: Mapping[str, Any], error: AuthorizationError) -> str | None:
        """Where to send the browser when the request itself was refused.

        Returns None when the ``redirect_uri`` cannot be trusted, because
        redirecting to an unvalidated URI is exactly the bug this endpoint
        exists to avoid — the route should render the error instead.
        """
        get = _reader(params)
        client_id = get("client_id")
        redirect_uri = get("redirect_uri")
        if not client_id or not redirect_uri:
            return None
        if not self.client_known(client_id) or not self.redirect_allowed(client_id,
                                                                        redirect_uri):
            return None
        query = {"error": error.error, "error_description": error.description}
        state = get("state")
        if state:
            query["state"] = state
        return _append_query(redirect_uri, query)

    # -------------------------------------------------------------- exchange
    def exchange(self, code: str, code_verifier: str, redirect_uri: str,
                 client_id: str) -> dict:
        """Turn a code plus its verifier into the token response.

        Verifies, in this order: the request is complete; the code exists and
        has not expired; it has not been used; it was issued to this
        ``redirect_uri`` and this ``client_id``; and
        ``BASE64URL(SHA256(verifier))`` equals the challenge that was recorded.

        A failed attempt burns the code, as RFC 6749 §4.1.2 requires — a
        verifier that does not match is indistinguishable from someone guessing
        at a stolen code, so the code does not get a second try.

        Returns exactly what :meth:`OAuthIssuer.issue` returns::
        ``{"access_token", "token_type", "expires_in", "scope"}``.
        """
        if not self.enabled:
            raise AuthorizationError(INVALID_REQUEST,
                                     "the authorization code flow is switched off",
                                     status_code=404)
        if not isinstance(code, str) or not code:
            raise AuthorizationError(INVALID_REQUEST, "code is required")
        if not isinstance(code_verifier, str) or not code_verifier:
            raise AuthorizationError(INVALID_REQUEST, "code_verifier is required")
        if not isinstance(redirect_uri, str) or not redirect_uri:
            raise AuthorizationError(INVALID_REQUEST, "redirect_uri is required")
        if not isinstance(client_id, str) or not client_id:
            raise AuthorizationError(INVALID_REQUEST, "client_id is required")

        key = _hash_code(code)
        with self._lock:
            self._prune()
            record = self._codes.get(key)
            if record is None:
                raise AuthorizationError(
                    INVALID_GRANT,
                    "the authorization code is unknown, expired or already used")
            if record.used:
                raise AuthorizationError(INVALID_GRANT,
                                         "the authorization code has already been used")
            if self._clock() >= record.expires_at:
                self._codes.pop(key, None)
                raise AuthorizationError(INVALID_GRANT,
                                         "the authorization code has expired")
            # Burn first, then verify: an attempt is an attempt.
            record.used = True
            expected_redirect = record.redirect_uri
            expected_client = record.client_id
            challenge = record.code_challenge

        if redirect_uri != expected_redirect:
            raise AuthorizationError(
                INVALID_GRANT,
                "redirect_uri does not match the one the code was issued for")
        if client_id != expected_client:
            raise AuthorizationError(
                INVALID_GRANT,
                "client_id does not match the one the code was issued for")
        try:
            actual = pkce_challenge(code_verifier)
        except (UnicodeEncodeError, ValueError):
            # A verifier outside ASCII cannot hash to a base64url challenge.
            raise AuthorizationError(INVALID_GRANT,
                                     "code_verifier does not match code_challenge")
        if not hmac.compare_digest(actual, challenge):
            raise AuthorizationError(INVALID_GRANT,
                                     "code_verifier does not match code_challenge")

        issued = self.issuer.issue_for_client(client_id)
        if issued is None:
            raise AuthorizationError(INVALID_GRANT,
                                     "client_id is no longer registered")
        return issued

    # ------------------------------------------------------------- housework
    def pending_codes(self) -> int:
        """How many unexpired codes are held.  For tests and ``/info``."""
        with self._lock:
            self._prune()
            return len(self._codes)

    def clear(self) -> None:
        with self._lock:
            self._codes.clear()

    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, record in self._codes.items()
                    if record.expires_at <= now]:
            self._codes.pop(key, None)


#: Names the same class is likely to be looked for under.  One class, two
#: spellings: ``PKCEFlow`` says what the flow is, ``AuthorizationServer`` says
#: what the object does.
PKCEFlow = AuthorizationServer
AuthorizationCodeFlow = AuthorizationServer


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _reader(params: Mapping[str, Any]) -> Callable[[str], str]:
    """One way to read a parameter whether it came from a dict or a query."""
    def get(name: str) -> str:
        value = params.get(name) if hasattr(params, "get") else None
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        return str(value).strip() if value is not None else ""
    return get


def _append_query(url: str, extra: Mapping[str, str]) -> str:
    """Add parameters to a URL, keeping any it already had."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query.extend((key, str(value)) for key, value in extra.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(query), parts.fragment))
