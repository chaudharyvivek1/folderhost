"""Path jail and token authentication.

Everything the API touches goes through :func:`resolve_in_root`.  A path is
accepted only if, after following every symlink, it still lives inside the
configured root directory.
"""

from __future__ import annotations

import hmac
import os
from pathlib import Path


class PathEscape(ValueError):
    """Raised when a requested path resolves outside the jail."""


def resolve_in_root(root: Path, rel: str | None) -> Path:
    """Return the absolute path for ``rel``, guaranteed to be inside ``root``.

    ``rel`` may be relative ("src/app.py"), absolute ("/home/me/box/x") or
    empty (the root itself).  Symlinks are resolved before the check, so a
    symlink inside the jail that points outside is rejected.
    """
    if rel is None or str(rel).strip() == "":
        return root
    text = str(rel)
    if "\x00" in text:
        raise PathEscape("path contains a NUL byte")

    candidate = Path(text)
    target = candidate if candidate.is_absolute() else (root / candidate)

    try:
        resolved = target.resolve(strict=False)
    except (OSError, RuntimeError) as exc:  # broken/looping symlinks
        raise PathEscape(f"cannot resolve path: {exc}") from exc

    if not _is_inside(root, resolved):
        raise PathEscape(f"path is outside the jail: {text}")
    return resolved


def _is_inside(root: Path, resolved: Path) -> bool:
    root = root.resolve()
    if resolved == root:
        return True
    try:
        resolved.relative_to(root)
        return True
    except ValueError:
        return False


def relpath(root: Path, path: Path) -> str:
    """Jail-relative POSIX path, for display and audit logs."""
    try:
        return path.relative_to(root.resolve()).as_posix() or "."
    except ValueError:
        return str(path)


def token_matches(expected: str, presented: str | None) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def extract_token(authorization: str | None, x_token: str | None) -> str | None:
    """Accept ``Authorization: Bearer <token>`` or ``X-Folderbox-Token: <token>``."""
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() in {"bearer", "token"} and value.strip():
            return value.strip()
        if not scheme.strip() or value.strip() == "":
            # A bare token in the Authorization header.
            if os.sep not in scheme and scheme.strip():
                return scheme.strip()
    if x_token:
        return x_token.strip()
    return None
