"""Path jail, safe file opening and token authentication.

Everything the API touches goes through :func:`resolve_in_root`.  A path is
accepted only if, after following every symlink, it still lives inside the
configured root directory.

Two layers, deliberately:

* :func:`resolve_in_root` - the check, done before anything is opened.
* :func:`open_read` / :func:`open_write` - ``O_NOFOLLOW`` so the final path
  component cannot be swapped for a symlink between the check and the open.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from pathlib import Path

#: Directories the API refuses to serve, even though they sit inside the jail.
#: ``.folderhost`` holds the audit log, the trash, the history and the handover
#: notes that carry the token.  ``.folderhost-tmp`` is the executor's scratch
#: directory - ``TMPDIR``/``TMP``/``TEMP`` for every command - so it can hold
#: anything a build dropped there.  A caller that already has the token should
#: still not be able to pull either back out through ``/read``.
PROTECTED_DIRS = frozenset({".folderhost", ".folderhost-tmp"})


class PathEscape(ValueError):
    """Raised when a requested path resolves outside the jail."""


def is_within(root: Path, resolved: Path) -> bool:
    """True when ``resolved`` is ``root`` itself or sits underneath it."""
    root = root.resolve()
    if resolved == root:
        return True
    try:
        resolved.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_in_root(root: Path, rel: str | None) -> Path:
    """Return the absolute path for ``rel``, guaranteed to be inside ``root``.

    ``rel`` may be relative ("src/app.py"), absolute ("/home/me/box/x") or
    empty (the root itself).  Symlinks are resolved before the check, so a
    symlink inside the jail that points outside is rejected.
    """
    if rel is None or str(rel).strip() == "":
        return root.resolve()
    text = str(rel)
    if "\x00" in text:
        raise PathEscape("path contains a NUL byte")

    candidate = Path(text)
    target = candidate if candidate.is_absolute() else (root / candidate)

    try:
        resolved = target.resolve(strict=False)
    except (OSError, RuntimeError) as exc:  # broken or looping symlinks
        raise PathEscape(f"cannot resolve path: {exc}") from exc

    if not is_within(root, resolved):
        raise PathEscape(f"path is outside the jail: {text}")
    return resolved


def is_protected(root: Path, path: Path) -> bool:
    """True when ``path`` sits inside a protected state directory."""
    try:
        parts = path.relative_to(root.resolve()).parts
    except ValueError:
        return False
    return bool(parts) and parts[0] in PROTECTED_DIRS


def ip_allowed(rules, ip: str) -> bool:
    """Check ``ip`` against an allowlist of exact addresses and CIDR blocks.

    An empty allowlist means "no restriction" - the default, so existing
    setups keep working.  A rule that cannot be parsed is ignored rather than
    silently widening access.
    """
    rules = tuple(r for r in (rules or ()) if str(r).strip())
    if not rules:
        return True
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    for rule in rules:
        rule = str(rule).strip()
        try:
            if "/" in rule:
                if addr in ipaddress.ip_network(rule, strict=False):
                    return True
            elif addr == ipaddress.ip_address(rule):
                return True
        except ValueError:
            continue
    return False


def relpath(root: Path, path: Path) -> str:
    """Jail-relative POSIX path, for display and audit logs."""
    try:
        return path.relative_to(root.resolve()).as_posix() or "."
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------- #
# file opening
# --------------------------------------------------------------------------- #
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


def open_read(path: Path):
    """Open a jailed file for reading, refusing a symlink as the last component.

    ``resolve_in_root`` has already followed and validated symlinks, so the
    path handed here should contain none; ``O_NOFOLLOW`` closes the window
    where an attacker swaps it in between the check and the open.
    """
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_BINARY)
    return os.fdopen(fd, "rb")


def open_write(path: Path, append: bool = False):
    """Open a jailed file for writing with the same symlink protection."""
    flags = os.O_WRONLY | os.O_CREAT | _O_NOFOLLOW | _O_BINARY
    flags |= os.O_APPEND if append else os.O_TRUNC
    fd = os.open(path, flags, 0o644)
    return os.fdopen(fd, "ab" if append else "wb")


# --------------------------------------------------------------------------- #
# tokens
# --------------------------------------------------------------------------- #
def token_matches(expected: str, presented: str | None) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def extract_token(authorization: str | None, x_token: str | None) -> str | None:
    """Accept ``Authorization: Bearer <token>`` or ``X-Folderhost-Token: <token>``."""
    if authorization:
        scheme, sep, value = authorization.partition(" ")
        scheme = scheme.strip()
        value = value.strip()
        if sep and value:
            if scheme.lower() in {"bearer", "token"}:
                return value
        elif not sep and scheme and scheme.lower() not in {"bearer", "token", "basic"}:
            # A bare token, no scheme prefix.
            return scheme
    if x_token:
        token = x_token.strip()
        if token:
            return token
    return None
