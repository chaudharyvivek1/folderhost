"""Where the hub is allowed to send a request, and how it gets there.

Every outbound connection the hub makes goes through :func:`fetch`.  That is the
whole point: one place decides, so a probe, a health check, a version check and a
forwarded request cannot disagree about what is safe.

What this defends against, in the order the checks run:

* **A URL that is not a URL.** Embedded credentials (``http://user:pw@host``),
  backslashes, control characters and whitespace are refused rather than
  normalised into something surprising.
* **Plaintext.** HTTPS is required unless the destination is loopback or the
  operator has opted in - a device token is a credential and does not travel in
  the clear.
* **A destination the operator did not choose.** Loopback, link-local, private
  ranges, multicast, unspecified and the cloud metadata addresses are refused by
  default, each with its own opt-in.
* **DNS rebinding.** The host is resolved once, the connection is made, and the
  peer address is then checked against what was validated. A name that resolves
  to something else between the two steps is caught before a byte is sent.
* **Redirects.** They are not followed at all. A 302 is returned to the caller
  as a 302.
* **A response that never ends.** At most ``max_bytes`` is read.

``http.client`` rather than ``urllib`` is deliberate: urllib follows redirects
and has no hook for checking the peer address, and this needs both.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

#: Hosts that answer with credentials for the machine, not the application.
METADATA_ADDRESSES = frozenset({
    "169.254.169.254",          # AWS, GCP, Azure, DigitalOcean
    "169.254.170.2",            # AWS ECS task metadata
    "100.100.100.200",          # Alibaba Cloud
    "fd00:ec2::254",            # AWS IMDSv6
    "metadata.google.internal",
})

#: A response bigger than this is truncated, not buffered.
DEFAULT_MAX_BYTES = 10 * 1024 * 1024

#: Ports a device is allowed to live on unless the operator says otherwise.
DEFAULT_PORTS = frozenset({80, 443, 8080, 8443, 8787, 8788})


class DestinationError(ValueError):
    """The hub will not talk to this address, and says why."""


@dataclass(frozen=True)
class Policy:
    """What the operator has authorised.  Every default is the safe one."""

    allow_plaintext: bool = False
    allow_private: bool = False
    allow_loopback: bool = False
    allow_metadata: bool = False
    allowed_hosts: frozenset[str] = frozenset()
    allowed_ports: frozenset[int] = DEFAULT_PORTS
    max_bytes: int = DEFAULT_MAX_BYTES
    timeout: float = 20.0

    @classmethod
    def from_env(cls, env: dict[str, str], timeout: float = 20.0,
                 max_bytes: int = DEFAULT_MAX_BYTES) -> "Policy":
        def flag(name: str) -> bool:
            return (env.get(name) or "").strip().lower() in ("1", "true", "yes", "on")

        hosts = frozenset(
            part.strip().lower()
            for part in (env.get("FOLDERHOST_HUB_ALLOWED_HOSTS") or "").split(",")
            if part.strip()
        )
        ports = {int(p) for p in (env.get("FOLDERHOST_HUB_ALLOWED_PORTS") or "").split(",")
                 if p.strip().isdigit()} or set(DEFAULT_PORTS)
        return cls(
            allow_plaintext=flag("FOLDERHOST_HUB_ALLOW_PLAINTEXT"),
            allow_private=flag("FOLDERHOST_HUB_ALLOW_PRIVATE"),
            allow_loopback=flag("FOLDERHOST_HUB_ALLOW_LOOPBACK"),
            allow_metadata=flag("FOLDERHOST_HUB_ALLOW_METADATA"),
            allowed_hosts=hosts,
            allowed_ports=frozenset(ports),
            max_bytes=max_bytes,
            timeout=timeout,
        )


@dataclass(frozen=True)
class Target:
    """A validated destination: what was asked for, and what it resolved to."""

    url: str
    scheme: str
    host: str
    port: int
    path: str
    addresses: tuple[str, ...] = field(default_factory=tuple)


def _reject_ambiguous(raw: str) -> None:
    if not raw or not raw.strip():
        raise DestinationError("the device URL is empty")
    if raw != raw.strip():
        raise DestinationError("the device URL has leading or trailing whitespace")
    for bad, why in (("\\", "a backslash"), ("@", "an embedded credential"),
                     ("\n", "a newline"), ("\r", "a carriage return"),
                     ("\t", "a tab"), (" ", "a space")):
        if bad in raw:
            raise DestinationError(f"the device URL contains {why}, which is refused")


def validate(raw: str, policy: Policy) -> Target:
    """Canonicalise and check a destination.  Raises :class:`DestinationError`."""
    _reject_ambiguous(raw)
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise DestinationError(f"only http and https are supported, not {parts.scheme or 'nothing'!r}")
    if parts.username or parts.password:
        raise DestinationError("credentials in the URL are refused; the token is the credential")
    if parts.fragment:
        raise DestinationError("the device URL must not carry a fragment")

    host = (parts.hostname or "").lower()
    if not host:
        raise DestinationError("the device URL has no host")
    if host.endswith("."):
        host = host[:-1]                    # a trailing dot is the same name
    if not host.isascii():
        raise DestinationError("the host must be ASCII; use the punycode form")

    # A metadata name is never a device, whatever the scheme or the port.
    if host in METADATA_ADDRESSES and not policy.allow_metadata:
        raise DestinationError(
            f"{host} is a cloud metadata address; it is refused because it "
            "answers with credentials for the machine")
    # An explicit allowlist is checked by name before anything is resolved, so a
    # name that cannot resolve still gets the useful message.
    if policy.allowed_hosts and host not in policy.allowed_hosts:
        raise DestinationError(
            f"{host} is not in FOLDERHOST_HUB_ALLOWED_HOSTS "
            f"({', '.join(sorted(policy.allowed_hosts))})")

    scheme = parts.scheme
    port = parts.port or (443 if scheme == "https" else 80)

    if port not in policy.allowed_ports:
        raise DestinationError(f"port {port} is not in FOLDERHOST_HUB_ALLOWED_PORTS")
    if scheme == "http" and not policy.allow_plaintext and not _is_loopback_name(host):
        raise DestinationError(
            "plain http is refused: a device token would travel in the clear. "
            "Use https, or set FOLDERHOST_HUB_ALLOW_PLAINTEXT=1 for a trusted network")

    addresses = _resolve(host)
    for address in addresses:
        _check_address(address, host, policy)

    # A device URL is a base, never a page: "/" is dropped so that joining a
    # route can never produce "//read".
    path = "" if parts.path in ("", "/") else parts.path
    url = urlunsplit((scheme, f"{host}:{port}" if _needs_port(scheme, port) else host,
                      path, "", ""))
    return Target(url=url, scheme=scheme, host=host, port=port, path=path,
                  addresses=addresses)


def _needs_port(scheme: str, port: int) -> bool:
    return not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80))


def _is_loopback_name(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _resolve(host: str) -> tuple[str, ...]:
    """Every address a name resolves to.  A name that resolves to nothing is refused."""
    try:
        ipaddress.ip_address(host)
        return (host,)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise DestinationError(f"cannot resolve {host}: {exc.strerror or exc}") from exc
    addresses = tuple(dict.fromkeys(info[4][0] for info in infos))
    if not addresses:
        raise DestinationError(f"{host} resolved to no addresses")
    return addresses


def _check_address(address: str, host: str, policy: Policy) -> None:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError as exc:
        raise DestinationError(f"{host} resolved to something unparseable: {address}") from exc

    if host in METADATA_ADDRESSES or address in METADATA_ADDRESSES:
        if not policy.allow_metadata:
            raise DestinationError(
                f"{host} is a cloud metadata address; it is refused because it "
                "answers with credentials for the machine")

    # An explicit allowlist entry overrides the range checks, by design: it is
    # how an operator authorises one private address without opening the range.
    allowed_by_name = host in policy.allowed_hosts or address in policy.allowed_hosts

    if ip.is_loopback:
        if policy.allow_loopback or allowed_by_name:
            return          # allowed, and not also judged as "private"
        raise DestinationError(
            f"{host} resolves to loopback ({address}); set "
            "FOLDERHOST_HUB_ALLOW_LOOPBACK=1 to allow a device on this machine")
    if ip.is_link_local:
        if policy.allow_private or allowed_by_name:
            return
        raise DestinationError(
            f"{host} resolves to a link-local address ({address}); set "
            "FOLDERHOST_HUB_ALLOW_PRIVATE=1 to allow it")
    if ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise DestinationError(f"{host} resolves to {address}, which is never a device")
    if ip.is_private and not (policy.allow_private or allowed_by_name):
        raise DestinationError(
            f"{host} resolves to a private address ({address}); set "
            "FOLDERHOST_HUB_ALLOW_PRIVATE=1 or list it in "
            "FOLDERHOST_HUB_ALLOWED_HOSTS")


# --------------------------------------------------------------------------- #
# the one place a request leaves the hub
# --------------------------------------------------------------------------- #
def fetch(url: str, *, policy: Policy, method: str = "POST", body: bytes = b"",
          headers: dict[str, str] | None = None,
          timeout: float | None = None) -> tuple[int, bytes, bool]:
    """Send one request to a validated destination.

    Returns ``(status, body, truncated)``.  Never follows a redirect, never
    retries, and never sends anything to an address the policy did not approve.
    """
    target = validate(url, policy)
    limit = policy.max_bytes
    request_timeout = timeout or policy.timeout

    connection: http.client.HTTPConnection
    if target.scheme == "https":
        context = ssl.create_default_context()      # verifies the certificate
        connection = http.client.HTTPSConnection(
            target.host, target.port, timeout=request_timeout, context=context)
    else:
        connection = http.client.HTTPConnection(
            target.host, target.port, timeout=request_timeout)

    try:
        connection.connect()
        # The name was resolved before the connection; this is the same check
        # after it, which is what closes the rebinding window.
        peer = connection.sock.getpeername()[0] if connection.sock else ""
        if peer and peer not in target.addresses:
            raise DestinationError(
                f"{target.host} connected to {peer}, which is not one of the "
                f"addresses validated ({', '.join(target.addresses)}); refusing "
                "to send the request")

        send = {"Host": target.host}
        send.update(headers or {})
        connection.request(method, target.path or "/", body=body, headers=send)
        response = connection.getresponse()
        data = response.read(limit + 1)
        truncated = len(data) > limit
        if truncated:
            data = data[:limit]
        return response.status, data, truncated
    except ssl.SSLError as exc:
        raise DestinationError(f"TLS failed for {target.host}: {exc.reason or exc}") from exc
    except socket.timeout as exc:
        raise TimeoutError(f"{target.host} did not answer within {request_timeout}s") from exc
    except OSError as exc:
        raise DestinationError(f"cannot reach {target.host}: {exc}") from exc
    finally:
        connection.close()


def fetch_json(url: str, *, policy: Policy, body: dict | None = None,
               headers: dict[str, str] | None = None,
               timeout: float | None = None,
               method: str = "POST") -> tuple[int, object, bool]:
    payload = json.dumps(body or {}).encode("utf-8") if method != "GET" else b""
    status, raw, truncated = fetch(
        url, policy=policy, method=method, body=payload,
        headers={"Content-Type": "application/json", **(headers or {})},
        timeout=timeout)
    try:
        return status, json.loads(raw.decode("utf-8")), truncated
    except (ValueError, UnicodeDecodeError):
        return status, raw.decode("utf-8", "replace")[:2000], truncated
