"""Undo for the two things an agent gets wrong permanently.

``/delete`` used to unlink, and ``/write`` used to truncate.  Both are
irreversible, and both are the operations an agent reaches for while it is
confident and wrong.  This module puts a copy somewhere the agent cannot reach
through the file API - ``.folderhost`` is already refused by every file route -
so the mistake costs a restore instead of a day.

* :class:`Trash` - ``/delete`` moves the target into ``.folderhost/trash/<id>/``
  with a manifest, and ``/restore`` puts it back.  Moving is a rename on the
  same volume, so a 5 GB folder costs nothing.
* :class:`History` - the previous contents of every file ``/write`` or
  ``/patch`` overwrites, kept to ``FOLDERHOST_HISTORY_KEEP`` versions per path,
  with ``/revert`` to go back.

Neither is a backup.  They live on the same disk, under the same user, and a
deliberate ``/purge`` removes them.  They exist to make a mistake survivable,
not to survive a disk failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import time
from pathlib import Path

from .security import relpath


def _entry_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def _tree_size(path: Path, cap: int = 2_000) -> tuple[int, int]:
    """(bytes, files) for a file or a folder, without walking a huge tree."""
    if path.is_file() or path.is_symlink():
        try:
            return path.lstat().st_size, 1
        except OSError:
            return 0, 0
    total = files = 0
    for base, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += (Path(base) / name).lstat().st_size
            except OSError:
                pass
            files += 1
            if files >= cap:
                return total, files
    return total, files


class Trash:
    """``/delete`` becomes a move into a folder the file API refuses."""

    def __init__(self, root: Path, enabled: bool = True) -> None:
        self.root = root.resolve()
        self.dir = self.root / ".folderhost" / "trash"
        self.enabled = bool(enabled)

    # ------------------------------------------------------------------ write
    def move(self, path: Path, agent: str = "owner") -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        entry_id = _entry_id()
        holder = self.dir / entry_id
        holder.mkdir(parents=True)
        payload = holder / "payload"

        size, files = _tree_size(path)
        kind = "dir" if path.is_dir() and not path.is_symlink() else "file"
        manifest = {
            "id": entry_id,
            "path": relpath(self.root, path),
            "kind": kind,
            "bytes": size,
            "files": files,
            "agent": agent,
            "deleted_at": time.time(),
        }
        # Rename where possible; shutil.move falls back to copy+delete across
        # volumes, which is the only case where this is expensive.
        shutil.move(str(path), str(payload))
        (holder / "manifest.json").write_text(
            json.dumps(manifest, indent=1), encoding="utf-8"
        )
        return manifest

    # ------------------------------------------------------------------- read
    def _manifest(self, entry_id: str) -> dict | None:
        try:
            raw = (self.dir / entry_id / "manifest.json").read_text("utf-8")
            return json.loads(raw)
        except (OSError, ValueError):
            return None

    def list(self) -> list[dict]:
        if not self.dir.is_dir():
            return []
        entries = []
        for child in self.dir.iterdir():
            if not child.is_dir():
                continue
            manifest = self._manifest(child.name)
            if manifest:
                manifest["age_s"] = round(time.time() - manifest["deleted_at"], 1)
                entries.append(manifest)
        return sorted(entries, key=lambda m: m["deleted_at"], reverse=True)

    def get(self, entry_id: str) -> dict | None:
        return self._manifest(entry_id)

    # ------------------------------------------------------------------ undo
    def restore(self, entry_id: str, overwrite: bool = False) -> dict:
        manifest = self._manifest(entry_id)
        if not manifest:
            raise KeyError(entry_id)
        holder = self.dir / entry_id
        payload = holder / "payload"
        if not payload.exists() and not payload.is_symlink():
            raise FileNotFoundError("the payload is gone from the trash")

        target = self.root / manifest["path"]
        if target.exists() and not overwrite:
            raise FileExistsError(f"{manifest['path']} exists again")

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        shutil.move(str(payload), str(target))
        shutil.rmtree(holder, ignore_errors=True)
        manifest["restored"] = True
        return manifest

    def purge(self, entry_id: str) -> dict:
        manifest = self._manifest(entry_id)
        holder = self.dir / entry_id
        if not holder.is_dir():
            raise KeyError(entry_id)
        shutil.rmtree(holder, ignore_errors=True)
        return {"id": entry_id, "purged": True,
                "path": (manifest or {}).get("path", "?")}

    def purge_all(self) -> dict:
        count = 0
        for child in list(self.dir.iterdir()) if self.dir.is_dir() else []:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                count += 1
        return {"purged": count}

    def size(self) -> dict:
        entries = self.list()
        return {"entries": len(entries),
                "bytes": sum(int(e.get("bytes") or 0) for e in entries)}


class History:
    """The previous contents of every file an overwrite replaced."""

    def __init__(self, root: Path, enabled: bool = True, keep: int = 10) -> None:
        self.root = root.resolve()
        self.dir = self.root / ".folderhost" / "history"
        self.enabled = bool(enabled)
        self.keep = max(1, int(keep))

    def _bucket(self, path: Path) -> Path:
        name = relpath(self.root, path)
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in path.name)
        return self.dir / f"{safe}-{digest}"

    def snapshot(self, path: Path, agent: str = "owner") -> str | None:
        """Copy the current contents aside.  Returns the version id, or None."""
        if not self.enabled or not path.is_file():
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        bucket = self._bucket(path)
        bucket.mkdir(parents=True, exist_ok=True)
        version = str(time.time_ns())
        (bucket / f"{version}.bak").write_bytes(data)
        meta = {"path": relpath(self.root, path), "agent": agent,
                "saved_at": time.time(), "bytes": len(data)}
        (bucket / f"{version}.json").write_text(json.dumps(meta), encoding="utf-8")
        self._prune(bucket)
        return version

    def _prune(self, bucket: Path) -> None:
        versions = sorted((p.stem for p in bucket.glob("*.bak")), reverse=True)
        for stale in versions[self.keep:]:
            for suffix in (".bak", ".json"):
                try:
                    (bucket / f"{stale}{suffix}").unlink()
                except OSError:
                    pass

    def list(self, path: Path) -> list[dict]:
        bucket = self._bucket(path)
        if not bucket.is_dir():
            return []
        out = []
        for bak in sorted(bucket.glob("*.bak"), reverse=True):
            meta = {}
            try:
                meta = json.loads((bucket / f"{bak.stem}.json").read_text("utf-8"))
            except (OSError, ValueError):
                pass
            try:
                size = bak.stat().st_size
            except OSError:
                size = 0
            out.append({
                "id": bak.stem,
                "path": relpath(self.root, path),
                "bytes": size,
                "saved_at": meta.get("saved_at", 0),
                "agent": meta.get("agent", "owner"),
            })
        return out

    def read(self, path: Path, version: str) -> bytes:
        bak = self._bucket(path) / f"{version}.bak"
        if not bak.is_file():
            raise KeyError(version)
        return bak.read_bytes()

    def revert(self, path: Path, version: str, agent: str = "owner") -> dict:
        data = self.read(path, version)
        # Snapshot what is there now, so the revert is itself undoable.
        self.snapshot(path, agent)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {"path": relpath(self.root, path), "reverted_to": version,
                "bytes": len(data)}
