"""Reliability: what survives a crash, and what stops a disk filling up.

Three small things, each fixing something the audit found:

* :class:`ProcessJournal` - the spawn registry used to be memory only, so a hard
  crash orphaned processes with no id to kill them through the API.  Records are
  now written to disk and reconciled at startup: the server reports what it
  thinks is still running and whether the pid is still alive.
* :class:`DiskGuard` - a free-space floor.  A runaway build or an agent writing
  a log file should stop at "the disk is nearly full", not at "the disk is full".
* :class:`Backup` - a tar.gz of a workspace, made on request.  It is not a
  scheduled backup and it is not off-site; it is a copy you can take before
  something risky, and put back yourself.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Directories a backup never includes: state, dependencies, and the trash.
SKIP_DIRS = {".folderhost", ".folderhost-tmp", ".git", "node_modules",
             "__pycache__", ".venv", "venv", "dist", "build", ".next"}


class ReliabilityError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# processes across a restart
# --------------------------------------------------------------------------- #
@dataclass
class SpawnRecord:
    id: str
    pid: int
    name: str
    cmd: str
    cwd: str
    started_at: float
    workspace: str = ""

    def as_dict(self) -> dict:
        return {"id": self.id, "pid": self.pid, "name": self.name,
                "cmd": self.cmd, "cwd": self.cwd,
                "started_at": self.started_at, "workspace": self.workspace}


class ProcessJournal:
    """Spawn records on disk, so a crash leaves a trail rather than a mystery."""

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._records: dict[str, SpawnRecord] = {}
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for entry in raw.get("processes", []) if isinstance(raw, dict) else []:
            try:
                record = SpawnRecord(**{k: entry[k] for k in entry
                                        if k in SpawnRecord.__dataclass_fields__})
            except (TypeError, ValueError):
                continue
            self._records[record.id] = record

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"processes": [r.as_dict() for r in self._records.values()]}
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, self.path)

    def remember(self, record: SpawnRecord) -> None:
        self._records[record.id] = record
        self._save()

    def forget(self, spawn_id: str) -> None:
        if self._records.pop(spawn_id, None) is not None:
            self._save()

    def records(self) -> list[SpawnRecord]:
        return sorted(self._records.values(), key=lambda r: r.started_at)

    def reconcile(self) -> list[dict]:
        """What was running before the restart, and what is still alive.

        Nothing is killed here.  A pid that has been reused by the operating
        system would make that a way to kill an unrelated process, so the answer
        is a report and an explicit choice.
        """
        found: list[dict] = []
        for record in self.records():
            alive = pid_alive(record.pid)
            found.append({**record.as_dict(), "alive": alive})
        return found


def is_elevated() -> bool:
    """Whether this process can do everything on the machine.

    ``root`` on POSIX, or an administrator token on Windows.  It matters
    because every protection in the API sits above a shell that inherits this:
    if the answer is True, a command run through /exec can change anything the
    operating system allows, and no role, lock or approval changes that.
    """
    if os.name == "nt":
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - not being able to tell is not a failure
            return False
    try:
        return os.geteuid() == 0  # type: ignore[attr-defined]
    except AttributeError:
        return False


def pid_alive(pid: int) -> bool:
    """Whether a pid exists, without assuming it is the same process."""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            return str(pid) in (completed.stdout or "")
        os.kill(pid, 0)
        return True
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


# --------------------------------------------------------------------------- #
# the disk
# --------------------------------------------------------------------------- #
class DiskGuard:
    """Refuse to write when the disk is nearly full.

    The floor is a floor on the *volume*, not on the workspace: a full disk
    breaks everything on the machine, and the point is to stop before that.
    """

    def __init__(self, root: Path, min_free_mb: int = 0) -> None:
        self.root = Path(root)
        self.min_free_bytes = max(0, int(min_free_mb)) * 1024 * 1024

    def free_bytes(self) -> int:
        try:
            return shutil.disk_usage(self.root).free
        except OSError:
            return 0

    def check(self) -> None:
        if not self.min_free_bytes:
            return
        free = self.free_bytes()
        if free < self.min_free_bytes:
            raise ReliabilityError(
                f"refusing to write: {free // (1024 * 1024)} MB free, below the "
                f"{self.min_free_bytes // (1024 * 1024)} MB floor "
                f"(FOLDERHOST_MIN_FREE_MB)"
            )

    def as_dict(self) -> dict:
        return {"free_bytes": self.free_bytes(),
                "floor_bytes": self.min_free_bytes,
                "ok": self.free_bytes() >= self.min_free_bytes}


# --------------------------------------------------------------------------- #
# backups
# --------------------------------------------------------------------------- #
class Backup:
    """A tar.gz of a workspace, made when you ask for one."""

    def __init__(self, root: Path, directory: Path | None = None,
                 keep: int = 5) -> None:
        self.root = Path(root)
        self.directory = Path(directory) if directory else self.root / ".folderhost" / "backups"
        self.keep = max(1, int(keep))

    def create(self, note: str = "") -> dict:
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"{stamp}-{os.urandom(2).hex()}.tar.gz"
        target = self.directory / name
        partial = target.with_suffix(".part")
        started = time.monotonic()
        files = 0
        with tarfile.open(partial, "w:gz") as archive:
            for path in sorted(self.root.rglob("*")):
                rel = path.relative_to(self.root)
                if any(part in SKIP_DIRS for part in rel.parts):
                    continue
                if not path.is_file() or path.is_symlink():
                    continue
                try:
                    archive.add(path, arcname=str(rel), recursive=False)
                    files += 1
                except OSError:
                    continue
        os.replace(partial, target)
        self._prune()
        return {"name": name, "path": str(target), "bytes": target.stat().st_size,
                "files": files, "note": note[:200],
                "duration_ms": int((time.monotonic() - started) * 1000)}

    def list(self) -> list[dict]:
        if not self.directory.is_dir():
            return []
        rows = []
        for path in self.directory.glob("*.tar.gz"):
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append({"name": path.name, "bytes": stat.st_size,
                         "created_at": stat.st_mtime,
                         "age_s": round(time.time() - stat.st_mtime, 1)})
        # Newest first by time, not by name: three backups inside one second
        # share a timestamp prefix, so the name says nothing about the order.
        return sorted(rows, key=lambda r: (r["created_at"], r["name"]), reverse=True)

    def path_of(self, name: str) -> Path:
        # A name is a file name, never a path: a caller cannot escape the folder.
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise ReliabilityError("name must be a plain file name")
        target = self.directory / name
        if not target.is_file():
            raise ReliabilityError(f"no such backup: {name}")
        return target

    def delete(self, name: str) -> bool:
        target = self.path_of(name)
        target.unlink()
        return True

    def _prune(self) -> None:
        rows = self.list()
        for row in rows[self.keep:]:
            try:
                (self.directory / row["name"]).unlink()
            except OSError:
                continue

    def as_dict(self) -> dict:
        return {"directory": str(self.directory), "keep": self.keep,
                "backups": self.list()}
