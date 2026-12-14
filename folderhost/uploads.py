"""Resumable uploads: a file arrives in pieces, or it does not arrive at all.

``/write`` takes a whole file in one request.  That is fine for a source file
and hopeless for a 2 GB archive over a flaky link: the request times out, and
the sender starts again from zero.  Appending with ``"append": true`` looks like
a fix and is not one - an append is not atomic, so two senders resuming the same
path interleave into a file that is neither of theirs, and nothing tells you it
happened.

This module is the honest version:

* **One writer per upload.**  A chunk declares the offset it belongs at.  If
  that is not where the file currently ends, the chunk is refused with both
  numbers in the message.  Two senders cannot interleave; the second one is
  told to look again.
* **Nothing partial at the destination.**  Chunks land in a temp file under
  ``<root>/.folderhost-tmp/uploads/``.  The destination path is written exactly
  once, by ``os.replace``, and only after the size and hash check out.
* **A restart does not lose the work.**  The temp files and a small JSON
  manifest survive a crash, so the next process can report what was abandoned
  and a sender can ask where it got to.
* **The jail still applies.**  A path is resolved through
  :func:`folderhost.security.resolve_in_root`, so ``../../etc/passwd`` is
  refused here exactly as it is at ``/write``.

Standard library only, and no POSIX-only calls: ``os.replace`` is atomic on
Windows as well as on Linux and macOS.

Typical use::

    up = uploads.begin(root, "big.bin", size=5_000_000, sha256="…")
    up = uploads.chunk(root, up["upload_id"], up["offset"], first_bytes)
    up = uploads.chunk(root, up["upload_id"], up["offset"], next_bytes)
    done = uploads.finish(root, up["upload_id"])
    # {"path": "big.bin", "bytes": 5000000, "sha256": "…"}
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

#: Where temp files and the manifest live, inside the root.
TMP_DIRNAME = ".folderhost-tmp"
UPLOAD_DIRNAME = "uploads"
MANIFEST_NAME = "manifest.json"

#: An upload nobody has touched for this long is abandoned.  A day is long
#: enough for a slow link and short enough that a dead client does not fill the
#: disk.
DEFAULT_TTL_S = 24 * 60 * 60

#: Read size when hashing.  Not a chunk size limit - the caller picks chunks.
HASH_CHUNK = 1 << 20

#: Refused as a destination: the temp area is ours, not the caller's.
#: (Named for the message in :meth:`UploadStore.begin`.)
TEMP_LABEL = f"{TMP_DIRNAME}/{UPLOAD_DIRNAME}"


#: The kinds of refusal, so a route can pick a status code without parsing
#: prose.  ``offset``/``size``/``hash`` are conflicts with the upload's own
#: state (409), ``unknown`` is a 404, ``path`` and ``request`` are the caller's
#: mistake (400), and ``state`` means the temp file and the record disagree
#: (409 - abort and start again).
CODES = ("offset", "size", "hash", "unknown", "path", "request", "state")


class UploadError(ValueError):
    """A chunk that does not belong, a size that does not add up, a bad path.

    ``code`` says which kind of refusal it is, one of :data:`CODES`.
    """

    def __init__(self, message: str, code: str = "request") -> None:
        super().__init__(message)
        self.code = code if code in CODES else "request"


# --------------------------------------------------------------------------- #
# the jail
# --------------------------------------------------------------------------- #
try:  # the real thing, when the rest of the package is importable
    from .security import PathEscape as _PathEscape
    from .security import resolve_in_root as _resolve_in_root
except Exception:  # pragma: no cover - only when used as a loose script
    _PathEscape = ValueError  # type: ignore[assignment,misc]
    _resolve_in_root = None  # type: ignore[assignment]


def _fallback_resolve(root: Path, rel: str) -> Path:
    """Resolve ``rel`` under ``root`` and refuse anything that leaves it.

    Used only if :mod:`folderhost.security` cannot be imported.  The check is a
    prefix check on the resolved paths, done component-wise by
    ``Path.relative_to`` so ``/box2`` is not mistaken for a child of ``/box``.
    """
    if "\x00" in rel:
        raise UploadError("path contains a NUL byte", "path")
    candidate = Path(rel)
    target = candidate if candidate.is_absolute() else (root / candidate)
    try:
        resolved = target.resolve(strict=False)
    except (OSError, RuntimeError) as exc:  # broken or looping symlinks
        raise UploadError(f"cannot resolve path: {exc}", "path") from exc
    if resolved != root:
        try:
            resolved.relative_to(root)
        except ValueError:
            raise UploadError(f"path is outside the jail: {rel}",
                              "path") from None
    return resolved


def resolve_path(root: Path | str, rel: str) -> Path:
    """Absolute path for ``rel``, guaranteed to sit inside ``root``."""
    root = Path(root).resolve()
    text = str(rel or "").strip()
    if not text:
        raise UploadError("an upload needs a destination path", "path")
    if _resolve_in_root is not None:
        try:
            return _resolve_in_root(root, text)
        except _PathEscape as exc:
            raise UploadError(str(exc), "path") from exc
    return _fallback_resolve(root, text)


def _relpath(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix() or "."
    except ValueError:  # pragma: no cover - resolve_path already refused these
        return path.as_posix()


def _clean_sha256(value: str | None) -> str:
    if value is None:
        return ""
    text = str(value).strip().lower()
    if not text:
        return ""
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        raise UploadError(
            f"sha256 must be 64 hex characters, got {len(text)} characters",
            "request",
        )
    return text


def _clean_size(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        size = int(value)
    except (TypeError, ValueError):
        raise UploadError(f"size must be an integer, got {value!r}",
                          "request") from None
    if size < 0:
        raise UploadError(f"size must not be negative, got {size}", "request")
    return size


def sha256_of(path: Path) -> str:
    """The hash of a file on disk, read in blocks so size does not matter."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(HASH_CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# the store
# --------------------------------------------------------------------------- #
class UploadStore:
    """Pending uploads for one root: temp files, and a manifest beside them."""

    def __init__(self, root: Path | str, ttl_s: int = DEFAULT_TTL_S,
                 manifest: Path | str | None = None) -> None:
        self.root = Path(root).resolve()
        self.ttl_s = max(60, int(ttl_s))
        self.dir = self.root / TMP_DIRNAME / UPLOAD_DIRNAME
        self.manifest = (Path(manifest) if manifest
                         else self.dir / MANIFEST_NAME)
        self._lock = threading.RLock()
        self._uploads: dict[str, dict] = {}
        self._loaded = False

    # ---------------------------------------------------------------- storage
    def _ensure_loaded(self) -> None:
        """Read the manifest once, and trust the temp files over the record.

        The file size is the truth: a crash between ``write`` and ``_save``
        would otherwise leave the manifest claiming one byte less than the
        file holds, and every following chunk would be refused.
        """
        if self._loaded:
            return
        self._loaded = True
        self._load()

    def _load(self) -> None:
        if not self.manifest.is_file():
            return
        try:
            raw = json.loads(self.manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        entries = raw.get("uploads", []) if isinstance(raw, dict) else []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            upload_id = str(entry.get("upload_id") or "")
            temp_name = str(entry.get("temp") or "")
            path = str(entry.get("path") or "")
            if not upload_id or not temp_name or not path:
                continue
            temp = self.dir / temp_name
            try:
                size_on_disk = temp.stat().st_size
            except OSError:
                continue  # temp is gone; the upload is gone with it
            try:
                declared = (None if entry.get("size") is None
                            else int(entry["size"]))
            except (TypeError, ValueError):
                declared = None
            self._uploads[upload_id] = {
                "upload_id": upload_id,
                "path": path,
                "size": declared,
                "sha256": str(entry.get("sha256") or "").lower(),
                "temp": temp_name,
                "offset": size_on_disk,
                "created_at": float(entry.get("created_at") or time.time()),
                "updated_at": float(entry.get("updated_at") or time.time()),
                "agent": str(entry.get("agent") or ""),
            }

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1,
                   "uploads": [dict(record) for record in
                               sorted(self._uploads.values(),
                                      key=lambda r: r["created_at"])]}
        tmp = self.manifest.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, self.manifest)

    def _temp_path(self, record: dict) -> Path:
        return self.dir / record["temp"]

    def _prune(self) -> None:
        """Drop uploads nobody has touched within the TTL, and their temp files."""
        cutoff = time.time() - self.ttl_s
        stale = [r for r in self._uploads.values() if r["updated_at"] < cutoff]
        if not stale:
            return
        for record in stale:
            self._uploads.pop(record["upload_id"], None)
            try:
                self._temp_path(record).unlink()
            except OSError:
                pass
        self._save()

    # ------------------------------------------------------------------- read
    def stat(self, upload_id: str) -> dict:
        """Where a pending upload got to.  Handy after a dropped connection."""
        with self._lock:
            self._ensure_loaded()
            return self._view(self._record(upload_id))

    def list_pending(self) -> list[dict]:
        """Every upload still waiting, oldest first.  Abandoned ones pruned."""
        with self._lock:
            self._ensure_loaded()
            self._prune()
            return [self._view(r) for r in
                    sorted(self._uploads.values(),
                           key=lambda r: r["created_at"])]

    def _view(self, record: dict) -> dict:
        return {
            "upload_id": record["upload_id"],
            "path": record["path"],
            "offset": record["offset"],
            "size": record["size"],
            "sha256": record["sha256"],
            "agent": record["agent"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "age_s": round(time.time() - record["created_at"], 1),
        }

    def _record(self, upload_id: str) -> dict:
        record = self._uploads.get(str(upload_id or ""))
        if record is None:
            raise UploadError(
                f"unknown upload: {upload_id!r}. It was never begun, or it was "
                f"finished, aborted or pruned. POST /uploads to start again.",
                "unknown",
            )
        return record

    # ------------------------------------------------------------------ write
    def begin(self, path: str, size: int | None = None,
              sha256: str | None = None, agent: str = "") -> dict:
        """Open an upload for ``path``.  Nothing is written at ``path`` yet."""
        with self._lock:
            self._ensure_loaded()
            self._prune()
            destination = resolve_path(self.root, path)
            if self._inside_temp(destination):
                raise UploadError(
                    f"{path} is inside {TEMP_LABEL}, which is where uploads are "
                    f"staged; pick another destination",
                    "path",
                )
            if destination.is_dir():
                raise UploadError(f"{path} is a directory", "path")
            expected = _clean_size(size)
            digest = _clean_sha256(sha256)
            upload_id = secrets.token_hex(8)
            temp_name = f"{upload_id}.part"
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / temp_name, "wb"):
                pass  # create it empty, so a restart can find it
            now = time.time()
            record = {
                "upload_id": upload_id,
                "path": _relpath(self.root, destination),
                "size": expected,
                "sha256": digest,
                "temp": temp_name,
                "offset": 0,
                "created_at": now,
                "updated_at": now,
                "agent": str(agent or "")[:100],
            }
            self._uploads[upload_id] = record
            self._save()
            return {"upload_id": upload_id, "offset": 0, "size": expected,
                    "sha256": digest, "path": record["path"]}

    def chunk(self, upload_id: str, offset: int, data: bytes) -> dict:
        """Append one chunk.  ``offset`` must be exactly where the file ends."""
        payload = self._as_bytes(data)
        with self._lock:
            self._ensure_loaded()
            record = self._record(upload_id)
            current = record["offset"]
            try:
                given = int(offset)
            except (TypeError, ValueError):
                raise UploadError(
                    f"upload {upload_id}: offset must be an integer, "
                    f"got {offset!r}; the next chunk belongs at {current}",
                    "request",
                ) from None
            if given != current:
                raise UploadError(
                    f"upload {upload_id}: chunk claims offset {given} but "
                    f"{current} bytes are already written. Resume from "
                    f"offset {current}, or abort and start again.",
                    "offset",
                )
            declared = record["size"]
            if declared is not None and current + len(payload) > declared:
                raise UploadError(
                    f"upload {upload_id}: {current} + {len(payload)} bytes "
                    f"exceeds the declared size of {declared}",
                    "size",
                )
            temp = self._temp_path(record)
            try:
                on_disk = temp.stat().st_size
            except OSError:
                raise UploadError(
                    f"upload {upload_id}: the temp file has gone; abort it and "
                    f"start again",
                    "state",
                ) from None
            if on_disk != current:
                raise UploadError(
                    f"upload {upload_id}: the temp file holds {on_disk} bytes "
                    f"but {current} were recorded; abort it and start again",
                    "state",
                )
            with open(temp, "ab") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            record["offset"] = current + len(payload)
            record["updated_at"] = time.time()
            self._save()
            return {"upload_id": upload_id,
                    "received": record["offset"],
                    "offset": record["offset"],
                    "chunk_bytes": len(payload),
                    "size": declared,
                    "complete": declared is not None
                    and record["offset"] == declared}

    def finish(self, upload_id: str) -> dict:
        """Verify and move into place.  The destination is written once."""
        with self._lock:
            self._ensure_loaded()
            record = self._record(upload_id)
            temp = self._temp_path(record)
            try:
                actual = temp.stat().st_size
            except OSError:
                raise UploadError(
                    f"upload {upload_id}: the temp file has gone; nothing to "
                    f"finish",
                    "state",
                ) from None
            declared = record["size"]
            if declared is not None and actual != declared:
                raise UploadError(
                    f"upload {upload_id}: expected {declared} bytes but "
                    f"{actual} arrived. {record['path']} is untouched; send the "
                    f"missing {declared - actual} bytes from offset {actual} "
                    f"and finish again.",
                    "size",
                )
            digest = sha256_of(temp)
            if record["sha256"] and digest != record["sha256"]:
                raise UploadError(
                    f"upload {upload_id}: sha256 is {digest} but "
                    f"{record['sha256']} was declared. {record['path']} is "
                    f"untouched; abort this upload and send it again.",
                    "hash",
                )
            destination = resolve_path(self.root, record["path"])
            if destination.is_dir():
                raise UploadError(f"{record['path']} is a directory", "path")
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temp, destination)
            self._uploads.pop(upload_id, None)
            self._save()
            return {"path": record["path"], "bytes": actual, "sha256": digest}

    def abort(self, upload_id: str) -> dict:
        """Throw the partial file away.  The destination is never touched."""
        with self._lock:
            self._ensure_loaded()
            record = self._record(upload_id)
            temp = self._temp_path(record)
            self._uploads.pop(upload_id, None)
            try:
                temp.unlink()
            except OSError:
                pass
            self._save()
            return {"upload_id": upload_id, "aborted": True,
                    "path": record["path"],
                    "bytes_discarded": record["offset"]}

    # ----------------------------------------------------------------- helpers
    def _inside_temp(self, path: Path) -> bool:
        try:
            path.relative_to(self.root / TMP_DIRNAME)
            return True
        except ValueError:
            return False

    @staticmethod
    def _as_bytes(data: Any) -> bytes:
        if isinstance(data, bytes):
            return data
        if isinstance(data, (bytearray, memoryview)):
            return bytes(data)
        raise UploadError(
            f"a chunk must be bytes, got {type(data).__name__}", "request"
        )


# --------------------------------------------------------------------------- #
# one store per root, so module-level calls share the manifest
# --------------------------------------------------------------------------- #
_STORES: dict[str, UploadStore] = {}
_REGISTRY = threading.Lock()


def store_for(root: Path | str, ttl_s: int | None = None) -> UploadStore:
    """The store for ``root``, created once and reused."""
    key = str(Path(root).resolve())
    with _REGISTRY:
        store = _STORES.get(key)
        if store is None:
            store = UploadStore(key, ttl_s=ttl_s or DEFAULT_TTL_S)
            _STORES[key] = store
        return store


def forget(root: Path | str) -> None:
    """Drop the in-memory store for ``root``.

    What a restart looks like: the next call re-reads the manifest and reports
    whatever temp files are still on disk.  Also how a test proves that.
    """
    with _REGISTRY:
        _STORES.pop(str(Path(root).resolve()), None)


def forget_all() -> None:
    with _REGISTRY:
        _STORES.clear()


# --------------------------------------------------------------------------- #
# module-level API - the shape the routes call
# --------------------------------------------------------------------------- #
def begin(root: Path | str, path: str, size: int | None = None,
          sha256: str | None = None, agent: str = "") -> dict:
    """Start an upload of ``path``.  Returns ``{upload_id, offset}`` (plus size)."""
    return store_for(root).begin(path, size=size, sha256=sha256, agent=agent)


def chunk(root: Path | str, upload_id: str, offset: int, data: bytes) -> dict:
    """Append a chunk at ``offset``.  Returns ``{received, offset}``."""
    return store_for(root).chunk(upload_id, offset, data)


def finish(root: Path | str, upload_id: str) -> dict:
    """Verify and publish.  Returns ``{path, bytes, sha256}``."""
    return store_for(root).finish(upload_id)


def abort(root: Path | str, upload_id: str) -> dict:
    """Discard a pending upload and its temp file."""
    return store_for(root).abort(upload_id)


def list_pending(root: Path | str) -> list[dict]:
    """Uploads still waiting, including any a restart found on disk."""
    return store_for(root).list_pending()


def stat(root: Path | str, upload_id: str) -> dict:
    """Where one pending upload got to."""
    return store_for(root).stat(upload_id)
