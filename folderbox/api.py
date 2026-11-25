"""HTTP API.  Every route except /healthz needs the token."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import platform
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import executor
from .config import VERSION, Config
from .security import PathEscape, extract_token, relpath, resolve_in_root, token_matches

MAX_LIST_ENTRIES = 5000


# --------------------------------------------------------------------------- #
# request models
# --------------------------------------------------------------------------- #
class ExecRequest(BaseModel):
    cmd: str = Field(..., description="Shell command line, run with bash -lc.")
    cwd: str = Field(".", description="Working directory, relative to the jail root.")
    timeout: int | None = Field(None, description="Seconds; clamped to the server maximum.")
    env: dict[str, str] | None = Field(None, description="Extra environment variables.")


class ReadRequest(BaseModel):
    path: str
    encoding: Literal["utf-8", "base64"] = "utf-8"
    offset: int = Field(0, ge=0, description="Byte offset to start from.")
    max_bytes: int | None = Field(None, ge=1)


class WriteRequest(BaseModel):
    path: str
    content: str
    encoding: Literal["utf-8", "base64"] = "utf-8"
    append: bool = False
    create_dirs: bool = True


class ListRequest(BaseModel):
    path: str = "."
    depth: int = Field(1, ge=1, le=8)
    show_hidden: bool = True


class MkdirRequest(BaseModel):
    path: str
    parents: bool = True


class MoveRequest(BaseModel):
    src: str
    dst: str
    overwrite: bool = False


class DeleteRequest(BaseModel):
    path: str
    recursive: bool = False


class SearchRequest(BaseModel):
    pattern: str
    path: str = "."
    glob: str = "*"
    regex: bool = False
    ignore_case: bool = True
    max_results: int = Field(200, ge=1, le=2000)
    max_file_bytes: int = Field(2_000_000, ge=1)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
class Audit:
    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, **fields: Any) -> None:
        if not self.path:
            return
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")


class Throttle:
    """Locks an IP out after repeated bad tokens."""

    def __init__(self, limit: int = 10, window: int = 300, lockout: int = 300):
        self.limit = limit
        self.window = window
        self.lockout = lockout
        self._state: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            hits = [t for t in self._state.get(ip, []) if now - t < self.lockout]
            self._state[ip] = hits
            return len(hits) < self.limit

    def fail(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            hits = [t for t in self._state.get(ip, []) if now - t < self.window]
            hits.append(now)
            self._state[ip] = hits

    def reset(self, ip: str) -> None:
        with self._lock:
            self._state.pop(ip, None)


def _client_ip(request: Request) -> str:
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        return cf
    return request.client.host if request.client else "unknown"


def create_app(config: Config) -> FastAPI:
    audit = Audit(config.audit_log)
    throttle = Throttle()
    semaphore = asyncio.Semaphore(config.max_concurrency)
    started_at = time.time()

    app = FastAPI(
        title="folderbox",
        version=VERSION,
        description="A token-protected terminal and file API for exactly one folder.",
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.state.config = config

    async def require_token(request: Request) -> str:
        ip = _client_ip(request)
        if not throttle.check(ip):
            raise HTTPException(429, "Too many failed attempts. Try again later.")
        presented = extract_token(
            request.headers.get("authorization"),
            request.headers.get("x-folderbox-token"),
        )
        if not token_matches(config.token, presented):
            throttle.fail(ip)
            audit.log(ip=ip, action="auth_failed", path=request.url.path)
            raise HTTPException(
                401,
                "Invalid or missing token. Send 'Authorization: Bearer <token>' "
                "or 'X-Folderbox-Token: <token>'.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        throttle.reset(ip)
        return ip

    def jail(rel: str | None) -> Path:
        try:
            return resolve_in_root(config.root, rel)
        except PathEscape as exc:
            raise HTTPException(403, str(exc)) from exc

    # ------------------------------------------------------------------ meta
    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "service": "folderbox", "version": VERSION}

    @app.api_route("/info", methods=["GET", "POST"])
    async def info(ip: str = Depends(require_token)) -> dict[str, Any]:
        disk = shutil.disk_usage(config.root)
        return {
            "version": VERSION,
            "root": str(config.root),
            "root_name": config.root.name,
            "host": platform.node(),
            "platform": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "disk": {"total": disk.total, "free": disk.free, "used": disk.used},
            "sandbox": config.sandbox,
            "limits": {
                "default_timeout": config.default_timeout,
                "max_timeout": config.max_timeout,
                "max_output_bytes": config.max_output,
                "max_read_bytes": config.max_read,
                "max_concurrency": config.max_concurrency,
            },
            "uptime_seconds": int(time.time() - started_at),
        }

    # ------------------------------------------------------------------ exec
    @app.post("/exec")
    async def exec_cmd(body: ExecRequest, request: Request,
                       ip: str = Depends(require_token)) -> JSONResponse:
        cwd = jail(body.cwd)
        if not cwd.is_dir():
            raise HTTPException(400, f"cwd is not a directory: {body.cwd}")

        timeout = body.timeout or config.default_timeout
        timeout = max(1, min(int(timeout), config.max_timeout))

        if semaphore.locked():
            raise HTTPException(
                429, f"Server is busy ({config.max_concurrency} commands already running)."
            )

        async with semaphore:
            try:
                result = await asyncio.to_thread(
                    executor.run,
                    body.cmd,
                    cwd,
                    config.root,
                    timeout,
                    config.max_output,
                    config.shell,
                    config.sandbox,
                    body.env,
                )
            except RuntimeError as exc:
                raise HTTPException(500, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

        audit.log(
            ip=ip, action="exec", cwd=relpath(config.root, cwd),
            cmd=body.cmd[:500], exit_code=result.exit_code,
            duration_ms=result.duration_ms, timed_out=result.timed_out,
        )
        return JSONResponse({
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_ms": result.duration_ms,
            "timed_out": result.timed_out,
            "truncated": result.truncated,
            "cwd": relpath(config.root, cwd),
            "sandbox": result.sandbox,
        })

    # ------------------------------------------------------------------ files
    @app.post("/read")
    async def read_file(body: ReadRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        if not path.is_file():
            raise HTTPException(404, f"not a file: {body.path}")
        limit = min(body.max_bytes or config.max_read, config.max_read)
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(min(body.offset, size))
            data = fh.read(limit)
        payload: dict[str, Any] = {
            "path": relpath(config.root, path),
            "size": size,
            "offset": body.offset,
            "truncated": body.offset + len(data) < size,
            "encoding": body.encoding,
        }
        if body.encoding == "base64":
            payload["content"] = base64.b64encode(data).decode("ascii")
        else:
            payload["content"] = data.decode("utf-8", "replace")
        audit.log(ip=ip, action="read", path=payload["path"], bytes=len(data))
        return payload

    @app.post("/write")
    async def write_file(body: WriteRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        if path == config.root:
            raise HTTPException(400, "path must name a file, not the root folder")
        if body.encoding == "base64":
            try:
                data = base64.b64decode(body.content, validate=True)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, f"invalid base64 content: {exc}") from exc
        else:
            data = body.content.encode("utf-8")
        if len(data) > config.max_file_write:
            raise HTTPException(
                413, f"content is {len(data)} bytes, limit is {config.max_file_write}"
            )
        if body.create_dirs:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.parent.is_dir():
            raise HTTPException(404, f"parent directory does not exist: {path.parent}")
        with path.open("ab" if body.append else "wb") as fh:
            fh.write(data)
        audit.log(ip=ip, action="write", path=relpath(config.root, path),
                  bytes=len(data), append=body.append)
        return {"path": relpath(config.root, path), "bytes_written": len(data),
                "append": body.append}

    @app.post("/list")
    async def list_dir(body: ListRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        base = jail(body.path)
        if not base.is_dir():
            raise HTTPException(404, f"not a directory: {body.path}")
        entries: list[dict[str, Any]] = []
        base_depth = len(base.parts)
        for current, dirs, files in os.walk(base):
            current_path = Path(current)
            if len(current_path.parts) - base_depth >= body.depth:
                dirs[:] = []
            if not body.show_hidden:
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                files = [f for f in files if not f.startswith(".")]
            for name in sorted(dirs):
                entries.append(_entry(current_path / name, True, config.root))
            for name in sorted(files):
                entries.append(_entry(current_path / name, False, config.root))
            if len(entries) >= MAX_LIST_ENTRIES:
                break
        truncated = len(entries) >= MAX_LIST_ENTRIES
        entries = entries[:MAX_LIST_ENTRIES]
        audit.log(ip=ip, action="list", path=relpath(config.root, base), entries=len(entries))
        return {"path": relpath(config.root, base), "count": len(entries),
                "truncated": truncated, "entries": entries}

    @app.post("/mkdir")
    async def mkdir(body: MkdirRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        if path.exists():
            return {"path": relpath(config.root, path), "created": False}
        path.mkdir(parents=body.parents, exist_ok=body.parents)
        audit.log(ip=ip, action="mkdir", path=relpath(config.root, path))
        return {"path": relpath(config.root, path), "created": True}

    @app.post("/move")
    async def move(body: MoveRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        src, dst = jail(body.src), jail(body.dst)
        if not src.exists():
            raise HTTPException(404, f"source does not exist: {body.src}")
        if src == config.root:
            raise HTTPException(400, "cannot move the root folder")
        if dst.exists() and not body.overwrite:
            raise HTTPException(409, f"destination exists: {body.dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.is_dir() and src.is_dir():
            shutil.rmtree(dst)
        elif dst.exists():
            dst.unlink()
        shutil.move(str(src), str(dst))
        audit.log(ip=ip, action="move", src=relpath(config.root, src),
                  dst=relpath(config.root, dst))
        return {"src": relpath(config.root, src), "dst": relpath(config.root, dst)}

    @app.post("/delete")
    async def delete(body: DeleteRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        if not config.allow_delete:
            raise HTTPException(403, "delete is disabled (FOLDERBOX_ALLOW_DELETE=0)")
        path = jail(body.path)
        if path == config.root:
            raise HTTPException(400, "refusing to delete the root folder")
        if not path.exists():
            raise HTTPException(404, f"does not exist: {body.path}")
        if path.is_dir():
            if not body.recursive:
                try:
                    path.rmdir()
                except OSError as exc:
                    raise HTTPException(
                        400, f"directory not empty ({exc}); pass recursive=true"
                    ) from exc
            else:
                shutil.rmtree(path)
        else:
            path.unlink()
        audit.log(ip=ip, action="delete", path=relpath(config.root, path),
                  recursive=body.recursive)
        return {"path": relpath(config.root, path), "deleted": True}

    @app.post("/search")
    async def search(body: SearchRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        base = jail(body.path)
        if not base.is_dir():
            raise HTTPException(404, f"not a directory: {body.path}")
        import re

        flags = re.IGNORECASE if body.ignore_case else 0
        try:
            needle = re.compile(body.pattern if body.regex else re.escape(body.pattern), flags)
        except re.error as exc:
            raise HTTPException(400, f"invalid pattern: {exc}") from exc

        hits: list[dict[str, Any]] = []
        for path in base.rglob(body.glob):
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > body.max_file_bytes:
                    continue
                text = path.read_text("utf-8", "replace")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if needle.search(line):
                    hits.append({"path": relpath(config.root, path), "line": lineno,
                                 "text": line[:400]})
                    if len(hits) >= body.max_results:
                        break
            if len(hits) >= body.max_results:
                break
        audit.log(ip=ip, action="search", pattern=body.pattern[:200], hits=len(hits))
        return {"pattern": body.pattern, "count": len(hits), "hits": hits}

    return app


def _entry(path: Path, is_dir: bool, root: Path) -> dict[str, Any]:
    try:
        stat = path.lstat()
        size = 0 if is_dir else stat.st_size
        mtime = int(stat.st_mtime)
        is_link = path.is_symlink()
    except OSError:
        size, mtime, is_link = 0, 0, False
    return {
        "name": path.name,
        "path": relpath(root, path),
        "type": "dir" if is_dir else "file",
        "size": size,
        "mtime": mtime,
        "symlink": is_link,
    }
