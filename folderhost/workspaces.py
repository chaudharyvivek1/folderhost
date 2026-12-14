"""Several folders, one server.

Until now an instance hosted exactly one directory.  This adds named
workspaces: each with its own root, its own ceiling and its own label, selected
per request with an ``X-Folderhost-Workspace`` header.

Two rules keep it honest:

* **The jail is per workspace.** A path is resolved against the workspace the
  request named, and ``..`` cannot climb out of it into another workspace -
  each root is its own jail, and there is no parent of a jail.
* **A workspace can lower a role, never raise it.** An ``owner`` token pointed
  at a workspace configured as ``viewer`` is a viewer there. The effective role
  is the lesser of the two, so a narrow workspace is safe even if the token is
  wide.

Backward compatibility is the default: a request that names no workspace gets
the default one, which for an existing install is the old ``FOLDERHOST_ROOT``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .auth import ROLE_CAPABILITIES

#: Ordered weakest to strongest.  A workspace may move a caller down this list.
ROLE_LADDER = ("viewer", "developer", "operator", "owner")

DEFAULT_ID = "default"


class WorkspaceError(ValueError):
    """Raised when a workspace is unknown or unusable."""


def weakest(*roles: str) -> str:
    """The least privileged of the roles given, ignoring unknown ones."""
    known = [r for r in roles if r in ROLE_LADDER]
    if not known:
        return "viewer"
    return min(known, key=ROLE_LADDER.index)


@dataclass(frozen=True)
class Workspace:
    id: str
    root: Path
    role: str = "owner"
    label: str = ""

    @property
    def name(self) -> str:
        return self.label or self.id

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.name,
            "root": str(self.root),
            "role": self.role,
            "capabilities": sorted(ROLE_CAPABILITIES.get(self.role, frozenset())),
        }


class WorkspaceBook:
    """The workspaces this instance serves, and which one is the default."""

    def __init__(self, workspaces=(), default: str | None = None,
                 skipped: list[str] | None = None) -> None:
        self._by_id: dict[str, Workspace] = {w.id: w for w in workspaces}
        self.skipped = skipped or []
        if default and default in self._by_id:
            self.default_id = default
        elif self._by_id:
            self.default_id = next(iter(self._by_id))
        else:
            raise WorkspaceError("no usable workspace was configured")

    # ------------------------------------------------------------------ load
    @classmethod
    def single(cls, root: Path) -> "WorkspaceBook":
        """The one-workspace shape every install had before this module."""
        return cls([Workspace(id=DEFAULT_ID, root=Path(root).resolve())])

    @classmethod
    def from_file(cls, path: Path) -> "WorkspaceBook":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkspaceError(f"cannot read {path}: {exc}") from exc
        return cls.from_mapping(data, source=str(path))

    @classmethod
    def from_mapping(cls, data: dict, source: str = "config") -> "WorkspaceBook":
        if not isinstance(data, dict):
            raise WorkspaceError(f"{source}: expected an object")
        entries = data.get("workspaces")
        if not isinstance(entries, list) or not entries:
            raise WorkspaceError(f"{source}: 'workspaces' must be a non-empty list")

        found: list[Workspace] = []
        skipped: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                skipped.append("an entry that is not an object")
                continue
            wid = str(entry.get("id") or "").strip()
            raw_root = str(entry.get("root") or "").strip()
            role = str(entry.get("role") or "owner").strip()
            if not wid or not raw_root:
                skipped.append(f"{wid or '?'}: needs both id and root")
                continue
            if wid in seen:
                skipped.append(f"{wid}: duplicate id")
                continue
            if role not in ROLE_LADDER:
                skipped.append(f"{wid}: unknown role {role!r}")
                continue
            root = Path(raw_root).expanduser()
            try:
                root = root.resolve()
            except OSError:
                skipped.append(f"{wid}: cannot resolve {raw_root}")
                continue
            if not root.is_dir():
                skipped.append(f"{wid}: {raw_root} is not a directory")
                continue
            seen.add(wid)
            found.append(Workspace(id=wid, root=root, role=role,
                                   label=str(entry.get("label") or "").strip()))
        if not found:
            raise WorkspaceError(
                f"{source}: no usable workspace ({'; '.join(skipped) or 'empty'})")
        return cls(found, default=str(data.get("default") or ""), skipped=skipped)

    # ------------------------------------------------------------------ read
    def get(self, workspace_id: str | None) -> Workspace:
        wid = (workspace_id or "").strip() or self.default_id
        try:
            return self._by_id[wid]
        except KeyError:
            raise WorkspaceError(
                f"unknown workspace: {wid} (have: {', '.join(sorted(self._by_id))})"
            ) from None

    @property
    def default(self) -> Workspace:
        return self._by_id[self.default_id]

    @property
    def ids(self) -> list[str]:
        return sorted(self._by_id)

    def __len__(self) -> int:
        return len(self._by_id)

    def list(self) -> list[dict]:
        return [w.as_dict() for w in
                sorted(self._by_id.values(), key=lambda w: w.id)]

    def effective_role(self, identity_role: str, workspace: Workspace) -> str:
        """The lesser of the token's role and the workspace's ceiling."""
        return weakest(identity_role, workspace.role)

    def effective_capabilities(self, identity_role: str,
                               workspace: Workspace) -> frozenset[str]:
        return ROLE_CAPABILITIES.get(
            self.effective_role(identity_role, workspace), frozenset())
