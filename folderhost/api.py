"""HTTP API.  Every route except /healthz needs the token."""

from __future__ import annotations

import asyncio
import base64
import contextvars
import fnmatch
import json
import os
import platform
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import (agents, approvals, auth, executor, mcp_http, oauth,
               jobs as jobs_module, mcp_auth, processes, profiles,
               redact as redactor, reliability, safety, tools, uploads,
               workspaces)
from .config import VERSION, Config, ConfigError, resolve_browser
from .security import (
    PathEscape,
    extract_token,
    ip_allowed,
    is_protected,
    is_within,
    open_read,
    open_write,
    relpath,
    resolve_in_root,
    token_matches,
)

MAX_LIST_ENTRIES = 5000
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


# --------------------------------------------------------------------------- #
# request models
# --------------------------------------------------------------------------- #
class ExecRequest(BaseModel):
    cmd: str = Field(..., description="Shell command line, run with bash -lc.")
    cwd: str = Field(".", description="Working directory, relative to the jail root.")
    timeout: int | None = Field(None, description="Seconds; clamped to the server maximum.")
    env: dict[str, str] | None = Field(None, description="Extra environment variables.")


class SpawnRequest(BaseModel):
    cmd: str = Field(..., description="Command line to start detached, run through the shell.")
    cwd: str = Field(".", description="Working directory, relative to the jail root.")
    name: str | None = Field(None, max_length=64, description="Label for /processes.")
    env: dict[str, str] | None = Field(None, description="Extra environment variables.")


class KillRequest(BaseModel):
    id: str
    force: bool = Field(False, description="SIGKILL / taskkill /F instead of asking.")


class LogsRequest(BaseModel):
    id: str
    max_bytes: int | None = Field(None, ge=1)
    tail: bool = Field(True, description="Return the end of the log, not the start.")


class DecideRequest(BaseModel):
    id: str
    allow: bool


class RevokeRequest(BaseModel):
    name: str


class BackupRef(BaseModel):
    name: str


class JobAddRequest(BaseModel):
    title: str
    payload: dict = Field(default_factory=dict)
    id: str | None = None
    owner: str | None = Field(None, description="Only this identity may claim it.")


class JobListRequest(BaseModel):
    state: str | None = None
    owner: str | None = None


class UploadBeginRequest(BaseModel):
    path: str
    size: int | None = Field(None, ge=0)
    sha256: str | None = None


class UploadChunkRequest(BaseModel):
    upload_id: str
    offset: int = Field(0, ge=0)
    data: str = Field(..., description="base64 of this chunk.")


class UploadRef(BaseModel):
    upload_id: str


class JobClaimRequest(BaseModel):
    lease_s: int | None = Field(None, ge=5, le=86_400)


class JobDoneRequest(BaseModel):
    id: str
    result: Any = None


class JobFailRequest(BaseModel):
    id: str
    error: str = ""
    retry: bool = True


class JobReleaseRequest(BaseModel):
    id: str


class ToolRequest(BaseModel):
    name: str
    args: dict = Field(default_factory=dict)


class AuditRequest(BaseModel):
    lines: int = Field(200, ge=1, le=5000)
    action: str | None = Field(None, description="Only records with this action.")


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
    #: Optimistic concurrency: the mtime the caller last saw.  A mismatch is a
    #: 409 instead of a silent overwrite of somebody else's work.
    if_mtime: int | None = None
    #: Nanosecond form of the same check - the one to use, because a second is
    #: long enough for two agents to disagree inside it.
    if_mtime_ns: int | None = None
    #: Content form: the sha256 of what you read.  Survives a copy, a checkout
    #: and a clock that disagrees, which a timestamp does not.
    if_sha256: str | None = None


class PatchRequest(BaseModel):
    path: str
    old: str = Field(..., min_length=1, description="Exact text to find.")
    new: str = Field("", description="What to put in its place.")
    count: int = Field(1, ge=0, description="0 replaces every occurrence.")
    if_mtime_ns: int | None = None
    if_sha256: str | None = None


class StatRequest(BaseModel):
    path: str


class LockRequest(BaseModel):
    path: str
    ttl_s: int | None = Field(None, ge=1)
    note: str = Field("", max_length=120)


class UnlockRequest(BaseModel):
    path: str


class RestoreRequest(BaseModel):
    id: str
    overwrite: bool = False


class PurgeRequest(BaseModel):
    id: str | None = None
    all: bool = False


class HistoryRequest(BaseModel):
    path: str


class RevertRequest(BaseModel):
    path: str
    id: str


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
    """Append-only JSONL log, rotated once when it grows past a limit."""

    def __init__(self, path: Path | None, max_bytes: int = 10_485_760):
        self.path = path
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, **fields: Any) -> None:
        if not self.path:
            return
        agent = agents.CURRENT_AGENT.get()
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
        # A command line is the one field that routinely carries a secret -
        # a bearer token, a database password, a URL with credentials.  The
        # audit log outlives the session, so redact before it is written.
        if isinstance(record.get("cmd"), str):
            record["cmd"] = redactor.redact(record["cmd"])
        if agent:
            record.setdefault("agent", agent)
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            try:
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    backup = self.path.with_suffix(self.path.suffix + ".1")
                    os.replace(self.path, backup)
            except OSError:
                pass
            try:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass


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


def create_app(config: Config) -> FastAPI:
    audit = Audit(config.audit_log, config.audit_max_bytes)
    throttle = Throttle()
    registry = processes.ProcessRegistry(
        root=config.root,
        max_processes=config.max_processes,
        enabled=config.allow_spawn,
        ttl_s=config.spawn_ttl,
        log_bytes=config.spawn_log_bytes,
    )
    # ---- workspaces -----------------------------------------------------
    try:
        if config.workspaces_file:
            spaces = workspaces.WorkspaceBook.from_file(config.workspaces_file)
        else:
            spaces = workspaces.WorkspaceBook.single(config.root)
    except workspaces.WorkspaceError as exc:
        # A broken workspace file must stop the server with a sentence somebody
        # can act on, not a traceback from the middle of a request.
        raise ConfigError(str(exc)) from exc
    CURRENT_WORKSPACE: contextvars.ContextVar = contextvars.ContextVar(
        "folderhost_workspace", default=None)

    def ws_root() -> Path:
        """The root of the workspace this request named, or the default."""
        ws = CURRENT_WORKSPACE.get()
        return ws.root if ws is not None else config.root

    def ws_id() -> str:
        ws = CURRENT_WORKSPACE.get()
        return ws.id if ws is not None else spaces.default_id

    book = auth.TokenBook(config.token, config.named_tokens,
                          ttl_s=config.token_ttl or None)
    issuer = oauth.OAuthIssuer(config.oauth_clients, ttl_s=config.oauth_ttl,
                               enabled=bool(config.oauth_clients))
    mcp = mcp_http.McpHttp(base_url=f"http://127.0.0.1:{config.port}",
                           version=VERSION,
                           call_timeout_s=config.mcp_call_timeout,
                           cancel_ttl_s=config.mcp_cancel_ttl)

    async def ask_a_human(summary: str) -> bool:
        """PKCE consent goes through the same gate as everything else."""
        try:
            await queue.gate("oauth", summary, "127.0.0.1")
            return True
        except approvals.Denied:
            return False

    auth_server = mcp_auth.AuthorizationServer(
        issuer, request_approval=ask_a_human,
        redirect_uris=config.oauth_redirect_uris,
        enabled=bool(config.oauth_clients and config.oauth_redirect_uris),
        code_ttl_s=config.oauth_code_ttl)
    trash = safety.Trash(config.root, enabled=config.trash)
    history = safety.History(config.root, enabled=config.history,
                             keep=config.history_keep)
    state_dir = config.root / ".folderhost"
    locks = agents.LockTable(ttl_s=config.lock_ttl, enabled=config.locks,
                             path=state_dir / "locks.json")
    queue_jobs = jobs_module.JobStore(state_dir / "jobs.json",
                                      default_lease=config.job_lease)
    journal = reliability.ProcessJournal(state_dir / "processes.json")
    plugin_tools, plugin_problems = tools.load_plugins(config.plugins_file)
    tool_table = {**tools.BY_NAME, **{t.name: t for t in plugin_tools}}
    guard = reliability.DiskGuard(config.root, config.min_free_mb)
    _backup_cache: dict[Path, reliability.Backup] = {}

    def backup_for() -> reliability.Backup:
        root = ws_root()
        if root not in _backup_cache:
            _backup_cache[root] = reliability.Backup(
                root, root / ".folderhost" / "backups", keep=config.backup_keep)
        return _backup_cache[root]
    queue = approvals.ApprovalQueue(
        enabled=config.approvals,
        routes=config.approve_routes,
        timeout_s=config.approval_timeout,
        default=config.approval_default,
        allow_cmds=config.approve_cmds,
        deny_cmds=config.deny_cmds,
        allowed_ips=config.approval_ips,
    )
    _trash_cache: dict[Path, safety.Trash] = {}
    _history_cache: dict[Path, safety.History] = {}

    def trash_for() -> safety.Trash:
        root = ws_root()
        if root not in _trash_cache:
            _trash_cache[root] = safety.Trash(root, enabled=config.trash)
        return _trash_cache[root]

    def history_for() -> safety.History:
        root = ws_root()
        if root not in _history_cache:
            _history_cache[root] = safety.History(
                root, enabled=config.history, keep=config.history_keep)
        return _history_cache[root]

    started_at = time.time()

    # Exact concurrency accounting (a Semaphore cannot be inspected reliably).
    running = 0
    running_lock = asyncio.Lock()
    # What is executing right now, so a stuck command can be seen - and stopped.
    inflight: dict[str, dict[str, Any]] = {}

    app = FastAPI(
        title="folderhost",
        version=VERSION,
        description="A token-protected terminal and file API for exactly one folder.",
        docs_url="/docs" if config.docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if config.docs else None,
    )
    app.state.config = config
    app.state.mcp = mcp

    # ------------------------------------------------------------------ guards
    max_body = config.max_file_write * 4 // 3 + 65_536

    @app.middleware("http")
    async def reject_oversized_bodies(request: Request, call_next):
        """Refuse a huge body before it is parsed into memory."""
        raw = request.headers.get("content-length")
        if raw and raw.isdigit() and int(raw) > max_body:
            audit.log(ip=_peer(request), action="body_too_large",
                      path=request.url.path, bytes=int(raw))
            return JSONResponse(
                {"detail": f"request body is {raw} bytes, limit is {max_body}"},
                status_code=413,
            )
        return await call_next(request)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        """Baseline browser hardening on every response.

        The API returns JSON, never HTML, so the policy can be maximally
        strict.  HSTS is only sent over https, which is the tunnel's case.
        """
        response = await call_next(request)
        if config.security_headers:
            headers = response.headers
            headers.setdefault("X-Content-Type-Options", "nosniff")
            headers.setdefault("X-Frame-Options", "DENY")
            headers.setdefault("Referrer-Policy", "no-referrer")
            headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
            headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
            if request.url.path in ("/ui", "/studio"):
                # The widget is one self-contained page: inline CSS and JS, and
                # same-origin fetches back to this API.  Everything else stays
                # forbidden, so the page cannot pull in a remote script.
                headers.setdefault(
                    "Content-Security-Policy",
                    "default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; img-src data:; "
                    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                )
            else:
                headers.setdefault(
                    "Content-Security-Policy",
                    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                )
            headers.setdefault("Cache-Control", "no-store")
            proto = request.headers.get("x-forwarded-proto", "").lower()
            if request.url.scheme == "https" or proto == "https":
                headers.setdefault(
                    "Strict-Transport-Security", "max-age=31536000"
                )
        return response

    def _peer(request: Request) -> str:
        """Address of the socket peer.  cloudflared connects from loopback."""
        return request.client.host if request.client else "unknown"

    def client_ip(request: Request) -> str:
        """Real client IP, but only when the header can be trusted.

        CF-Connecting-IP is set by cloudflared, which always connects from
        loopback.  A client that reaches the port directly could send any value
        it likes, so the header is ignored unless the peer is loopback (or the
        operator opted in with FOLDERHOST_TRUST_PROXY=1).
        """
        forwarded = request.headers.get("cf-connecting-ip")
        if forwarded and (config.trust_proxy or _peer(request) in LOOPBACK):
            return forwarded.strip()[:64] or _peer(request)
        return _peer(request)

    async def require_token(request: Request) -> str:
        ip = client_ip(request)
        if not ip_allowed(config.allow_ips, ip):
            audit.log(ip=ip, action="ip_denied", path=request.url.path)
            raise HTTPException(
                403, "This address is not allowed to use this server."
            )
        if not throttle.check(ip):
            raise HTTPException(429, "Too many failed attempts. Try again later.")
        presented = extract_token(
            request.headers.get("authorization"),
            request.headers.get("x-folderhost-token"),
        )
        identity = book.resolve(presented)
        if identity is None:
            identity = issuer.resolve(presented)
        if identity is None:
            throttle.fail(ip)
            audit.log(ip=ip, action="auth_failed", path=request.url.path)
            raise HTTPException(
                401,
                "Invalid or missing token. Send 'Authorization: Bearer <token>' "
                "or 'X-Folderhost-Token: <token>'.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        # Which workspace this request is about.  Absent means the default,
        # which is what every existing client sends.
        try:
            workspace = spaces.get(request.headers.get("x-folderhost-workspace"))
        except workspaces.WorkspaceError as exc:
            raise HTTPException(400, str(exc)) from exc
        CURRENT_WORKSPACE.set(workspace)
        request.state.workspace = workspace

        throttle.reset(ip)
        # /api/v2 is the same surface under a version prefix; the capability
        # table is keyed on the route, not the prefix.
        path = request.url.path
        if path.startswith("/api/v2/"):
            path = path[len("/api/v2"):]
        capability = auth.ROUTE_CAPABILITY.get(path)
        allowed = spaces.effective_capabilities(identity.role, workspace)
        if capability and capability not in allowed:
            audit.log(ip=ip, action="scope_denied", path=request.url.path,
                      agent=identity.name, role=identity.role,
                      workspace=workspace.id, capability=capability)
            raise HTTPException(
                403,
                f"{identity.name} ({identity.role}) cannot {capability} in "
                f"workspace {workspace.id} (ceiling: {workspace.role})",
            )
        throttle.reset(ip)
        agents.CURRENT_AGENT.set(identity.name)
        request.state.agent = identity.name
        request.state.identity = identity
        return ip

    async def require_approval(route: str, summary: str, ip: str,
                               cmd: str = "") -> None:
        """Block until the risky route is allowed, or raise 403."""
        try:
            decision = await queue.gate(route, summary, ip, cmd,
                                        agents.CURRENT_AGENT.get() or "owner")
        except approvals.Denied as exc:
            audit.log(ip=ip, action="approval_denied", route=route,
                      summary=summary[:200])
            raise HTTPException(403, str(exc)) from exc
        if decision and decision.get("id"):
            audit.log(ip=ip, action="approval_granted", route=route,
                      id=decision["id"], how=decision.get("auto"))

    def lock_name(rel: str) -> str:
        """Jail-relative name for a lock, without following symlinks.

        ``jail`` resolves links, which is right for reading and writing but
        wrong for locking: a link is a path you may want to lease before
        deleting it, and resolving it would either escape the jail or name the
        target instead of the link.
        """
        raw = Path(rel)
        target = raw if raw.is_absolute() else (ws_root() / raw)
        try:
            name = target.relative_to(ws_root()).as_posix()
        except ValueError:
            raise HTTPException(403, f"path is outside the jail: {rel}") from None
        return name or "."

    def jail(rel: str | None) -> Path:
        try:
            path = resolve_in_root(ws_root(), rel)
        except PathEscape as exc:
            raise HTTPException(403, str(exc)) from exc
        if is_protected(ws_root(), path):
            raise HTTPException(
                403, "the .folderhost state folder is not served by the API"
            )
        return path

    # ------------------------------------------------------------------ meta
    @app.get("/")
    async def index(request: Request):
        # A browser asking for a page gets the widget; an API client gets the
        # JSON hint.  Opening the tunnel URL in Chrome used to show a wall of
        # JSON, which is how the floating circle appeared to be missing.
        accepts = request.headers.get("accept", "")
        if config.ui and "text/html" in accepts:
            return RedirectResponse("/ui", status_code=302)
        # Unauthenticated, so it must not fingerprint the build: the version
        # lives behind the token at /info.
        return {"service": "folderhost", "ok": True,
                "hint": "GET /healthz, then POST /exec with your token."}

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        # Unauthenticated on purpose (tunnels and monitors need it), so it says
        # as little as possible: no version, no host, no paths.
        return {"ok": True, "service": "folderhost"}

    @app.api_route("/info", methods=["GET", "POST"])
    async def info(ip: str = Depends(require_token)) -> dict[str, Any]:
        disk = shutil.disk_usage(ws_root())
        return {
            "version": VERSION,
            "root": str(ws_root()),
            "root_name": ws_root().name,
            "host": platform.node(),
            "platform": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "disk": {"total": disk.total, "free": disk.free, "used": disk.used},
            "sandbox": config.sandbox_resolved,
            # The one production signal that overrides every other control.
            "elevated": reliability.is_elevated(),
            "browser": _browser_report(config),
            "profile": profiles.describe(
                config.profile,
                profiles.current_probe(sandbox=config.sandbox_resolved),
                dict(os.environ)),
            "isolation_note": ("running with administrator rights: a command "
                               "through /exec can change anything on this machine"
                               if reliability.is_elevated() else
                               "running as a normal user account"),
            "isolated": config.isolated,
            "sandbox_network": config.sandbox_net if config.isolated else True,
            "limits": {
                "default_timeout": config.default_timeout,
                "max_timeout": config.max_timeout,
                "max_output_bytes": config.max_output,
                "max_read_bytes": config.max_read,
                "max_concurrency": config.max_concurrency,
                "max_file_write_bytes": config.max_file_write,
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
        await require_approval("exec", body.cmd, ip, body.cmd)

        timeout = body.timeout or config.default_timeout
        timeout = max(1, min(int(timeout), config.max_timeout))

        async with running_lock:
            if running >= config.max_concurrency:
                raise HTTPException(
                    429,
                    f"Server is busy ({config.max_concurrency} commands already running).",
                )
            _bump(1)

        who = agents.CURRENT_AGENT.get() or "owner"
        if config.max_per_agent:
            mine = sum(1 for job in inflight.values() if job["agent"] == who)
            if mine >= config.max_per_agent:
                raise HTTPException(
                    429,
                    f"{who} already has {mine} command(s) running "
                    f"(FOLDERHOST_MAX_PER_AGENT={config.max_per_agent})",
                )

        job_id = secrets.token_hex(4)
        stop = threading.Event()
        inflight[job_id] = {
            "id": job_id, "cmd": body.cmd[:200], "cwd": relpath(ws_root(), cwd),
            "agent": agents.CURRENT_AGENT.get() or "owner",
            "started_at": time.time(), "timeout_s": timeout, "ip": ip,
        }

        async def watch_disconnect() -> None:
            """Stop the command when the caller gives up on it."""
            try:
                while True:
                    await asyncio.sleep(0.4)
                    if await request.is_disconnected():
                        stop.set()
                        return
            except asyncio.CancelledError:
                return

        watcher = asyncio.create_task(watch_disconnect())
        try:
            try:
                result = await asyncio.to_thread(
                    executor.run,
                    cmd=body.cmd,
                    cwd=cwd,
                    root=ws_root(),
                    timeout=timeout,
                    max_output=config.max_output,
                    shell=config.shell,
                    sandbox=config.sandbox_resolved,
                    env_extra=body.env,
                    network=config.sandbox_net,
                    stop_event=stop,
                )
            except RuntimeError as exc:
                raise HTTPException(500, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        finally:
            watcher.cancel()
            inflight.pop(job_id, None)
            async with running_lock:
                _bump(-1)

        audit.log(
            ip=ip, action="exec", cwd=relpath(ws_root(), cwd),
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
            "cancelled": result.cancelled,
            "cwd": relpath(ws_root(), cwd),
            "sandbox": result.sandbox,
        })

    # ------------------------------------------------------------------ files
    @app.post("/read")
    async def read_file(body: ReadRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        if path.is_dir():
            raise HTTPException(400, f"is a directory: {body.path}")
        if not path.is_file():
            raise HTTPException(404, f"not a file: {body.path}")
        limit = min(body.max_bytes or config.max_read, config.max_read)
        try:
            info = path.stat()
        except OSError as exc:
            raise HTTPException(400, f"cannot stat {body.path}: {exc}") from exc
        size = info.st_size
        try:
            with open_read(path) as fh:
                fh.seek(min(body.offset, size))
                data = fh.read(limit)
        except OSError as exc:
            raise HTTPException(400, f"cannot read {body.path}: {exc}") from exc
        payload: dict[str, Any] = {
            "path": relpath(ws_root(), path),
            "size": size,
            "mtime": int(info.st_mtime),
            "mtime_ns": int(info.st_mtime_ns),
            # The hash of the whole file, not of this slice: it is what a
            # later /write sends back as if_sha256 to prove it read this version.
            "sha256": (_sha256_of(path) if size <= config.max_read else ""),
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
    async def write_file(body: WriteRequest, request: Request,
                         ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        await require_approval(
            "write", f"{body.path}  ({len(body.content)} chars)", ip
        )
        who = getattr(request.state, "agent", "owner")
        try:
            guard.check()
        except reliability.ReliabilityError as exc:
            raise HTTPException(507, str(exc)) from exc
        try:
            locks.check(relpath(ws_root(), path), who)
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc
        if body.if_sha256 is not None:
            current_hash = _sha256_of(path)
            if body.if_sha256.strip().lower() != current_hash:
                raise HTTPException(
                    409,
                    f"{body.path} changed since you read it: sha256 is "
                    f"{current_hash}, you sent {body.if_sha256}. Read it again "
                    f"before writing.",
                )
        if body.if_mtime is not None or body.if_mtime_ns is not None:
            try:
                stat = path.stat() if path.exists() else None
            except OSError:
                stat = None
            current_s = int(stat.st_mtime) if stat else 0
            current_ns = int(stat.st_mtime_ns) if stat else 0
            if body.if_mtime_ns is not None:
                ok = current_ns == int(body.if_mtime_ns)
                sent = body.if_mtime_ns
                current = current_ns
            else:
                ok = current_s == int(body.if_mtime)
                sent = body.if_mtime
                current = current_s
            if not ok:
                raise HTTPException(
                    409,
                    f"{body.path} changed since you read it: mtime is {current}, "
                    f"you sent {sent}. Read it again before writing.",
                )
        if path == ws_root():
            raise HTTPException(400, "path must name a file, not the root folder")
        if path.is_dir():
            raise HTTPException(400, f"is a directory: {body.path}")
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
        if not body.append:
            history_for().snapshot(path, getattr(request.state, "agent", "owner"))
        if body.create_dirs:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.parent.is_dir():
            raise HTTPException(404, f"parent directory does not exist: {path.parent}")
        try:
            with open_write(path, append=body.append) as fh:
                fh.write(data)
        except OSError as exc:
            raise HTTPException(400, f"cannot write {body.path}: {exc}") from exc
        audit.log(ip=ip, action="write", path=relpath(ws_root(), path),
                  bytes=len(data), append=body.append)
        return {"path": relpath(ws_root(), path), "bytes_written": len(data),
                "append": body.append}

    @app.post("/list")
    async def list_dir(body: ListRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        base = jail(body.path)
        if not base.is_dir():
            raise HTTPException(404, f"not a directory: {body.path}")
        entries: list[dict[str, Any]] = []
        base_depth = len(base.parts)
        capped = False
        # followlinks=False: a symlinked directory is listed, never entered.
        for current, dirs, files in os.walk(base, followlinks=False):
            current_path = Path(current)
            if len(current_path.parts) - base_depth >= body.depth:
                dirs[:] = []
            # Never walk into the server's own state folder.
            dirs[:] = [d for d in dirs
                       if not is_protected(ws_root(), current_path / d)]
            if not body.show_hidden:
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                files = [f for f in files if not f.startswith(".")]
            for name in sorted(dirs):
                entries.append(_entry(current_path / name, True, ws_root()))
            for name in sorted(files):
                entries.append(_entry(current_path / name, False, ws_root()))
            if len(entries) >= min(MAX_LIST_ENTRIES, config.max_list_files):
                capped = True
                break
        truncated = capped
        entries = entries[:MAX_LIST_ENTRIES]
        audit.log(ip=ip, action="list", path=relpath(ws_root(), base), entries=len(entries))
        return {"path": relpath(ws_root(), base), "count": len(entries),
                "truncated": truncated, "entries": entries}

    @app.post("/mkdir")
    async def mkdir(body: MkdirRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        await require_approval("mkdir", body.path, ip)
        if path.exists():
            return {"path": relpath(ws_root(), path), "created": False}
        path.mkdir(parents=body.parents, exist_ok=body.parents)
        audit.log(ip=ip, action="mkdir", path=relpath(ws_root(), path))
        return {"path": relpath(ws_root(), path), "created": True}

    @app.post("/move")
    async def move(body: MoveRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        src, dst = jail(body.src), jail(body.dst)
        await require_approval("move", f"{body.src} -> {body.dst}", ip)
        try:
            for target in (src, dst):
                locks.check(relpath(ws_root(), target),
                            agents.CURRENT_AGENT.get() or "owner")
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc
        if not src.exists():
            raise HTTPException(404, f"source does not exist: {body.src}")
        if src == ws_root():
            raise HTTPException(400, "cannot move the root folder")
        if dst == src:
            raise HTTPException(400, "src and dst are the same path")
        if src.is_dir() and is_within(src, dst):
            raise HTTPException(400, "cannot move a folder inside itself")
        if dst.exists() and not body.overwrite:
            raise HTTPException(409, f"destination exists: {body.dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.is_dir() and src.is_dir():
            shutil.rmtree(dst)
        elif dst.exists():
            dst.unlink()
        shutil.move(str(src), str(dst))
        audit.log(ip=ip, action="move", src=relpath(ws_root(), src),
                  dst=relpath(ws_root(), dst))
        return {"src": relpath(ws_root(), src), "dst": relpath(ws_root(), dst)}

    @app.post("/delete")
    async def delete(body: DeleteRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        if not config.allow_delete:
            raise HTTPException(403, "delete is disabled (FOLDERHOST_ALLOW_DELETE=0)")
        await require_approval(
            "delete",
            f"{body.path}" + ("  (recursive)" if body.recursive else ""),
            ip,
        )

        # The lock check runs before the symlink shortcut below: deleting a
        # link is still deleting a path somebody may have leased.
        lock_target = lock_name(body.path)
        try:
            locks.check(lock_target, agents.CURRENT_AGENT.get() or "owner")
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc

        # A symlink is deleted as a link, never followed - even when its target
        # is outside the jail.  The link's own parent must be inside.
        try:
            raw = Path(body.path)
            link = raw if raw.is_absolute() else (ws_root() / raw)
            if link.is_symlink() and is_within(ws_root(), link.parent.resolve()):
                if link.resolve() == ws_root():
                    raise HTTPException(400, "refusing to delete the root folder")
                who = agents.CURRENT_AGENT.get() or "owner"
                if trash_for().enabled:
                    # A link is still something to undo; only the link moves,
                    # never the tree it points at.
                    entry = trash_for().move(link, who)
                    audit.log(ip=ip, action="delete", path=entry["path"],
                              recursive=body.recursive, was_symlink=True,
                              trash_id=entry["id"])
                    return {"path": entry["path"], "deleted": True,
                            "trashed": True, "trash_id": entry["id"],
                            "was_symlink": True}
                link.unlink()
                audit.log(ip=ip, action="delete", path=relpath(ws_root(), link),
                          recursive=body.recursive, was_symlink=True)
                return {"path": relpath(ws_root(), link), "deleted": True,
                        "was_symlink": True}
        except (OSError, RuntimeError, ValueError):
            pass

        path = jail(body.path)
        if path == ws_root():
            raise HTTPException(400, "refusing to delete the root folder")
        if not path.exists():
            raise HTTPException(404, f"does not exist: {body.path}")
        who = agents.CURRENT_AGENT.get() or "owner"
        if trash_for().enabled:
            # A move, not an unlink: /restore puts it back, and the copy sits
            # in .folderhost where the file API cannot reach it.
            try:
                entry = trash_for().move(path, who)
            except OSError as exc:
                raise HTTPException(400, f"cannot trash {body.path}: {exc}") from exc
            audit.log(ip=ip, action="delete", path=entry["path"],
                      recursive=body.recursive, trash_id=entry["id"])
            return {"path": entry["path"], "deleted": True, "trashed": True,
                    "trash_id": entry["id"], "bytes": entry["bytes"],
                    "restore": f"POST /restore {{\"id\": \"{entry['id']}\"}}"}
        if path.is_dir() and path.is_symlink():
            path.unlink()          # remove the link, never the tree it points at
        elif path.is_dir():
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
        audit.log(ip=ip, action="delete", path=relpath(ws_root(), path),
                  recursive=body.recursive)
        return {"path": relpath(ws_root(), path), "deleted": True}

    @app.post("/search")
    async def search(body: SearchRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        import re

        base = jail(body.path)
        if not base.is_dir():
            raise HTTPException(404, f"not a directory: {body.path}")
        flags = re.IGNORECASE if body.ignore_case else 0
        try:
            needle = re.compile(body.pattern if body.regex else re.escape(body.pattern), flags)
        except re.error as exc:
            raise HTTPException(400, f"invalid pattern: {exc}") from exc

        hits: list[dict[str, Any]] = []
        scanned = 0
        skipped = 0
        stopped_early = False
        deadline = time.monotonic() + config.search_budget_s

        # os.walk(followlinks=False) so a symlinked directory is never entered.
        for current, dirs, files in os.walk(base, followlinks=False):
            if time.monotonic() > deadline:
                stopped_early = True
                break
            current_path = Path(current)
            dirs[:] = [d for d in dirs
                       if not is_protected(ws_root(), current_path / d)]
            for name in files:
                if not fnmatch.fnmatch(name, body.glob):
                    continue
                path = current_path / name
                scanned += 1
                if scanned > config.max_search_files:
                    stopped_early = True
                    break
                try:
                    resolved = path.resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                # Belt and braces: never read a byte from outside the jail,
                # even if a symlink slipped in somehow.
                if not is_within(ws_root(), resolved):
                    skipped += 1
                    continue
                try:
                    if resolved.stat().st_size > body.max_file_bytes:
                        continue
                    with open_read(resolved) as fh:
                        text = fh.read(body.max_file_bytes).decode("utf-8", "replace")
                except OSError:
                    continue
                for lineno, line in enumerate(text.splitlines(), 1):
                    if needle.search(line):
                        hits.append({"path": relpath(ws_root(), resolved),
                                     "line": lineno, "text": line[:400]})
                        if len(hits) >= body.max_results:
                            stopped_early = True
                            break
                if len(hits) >= body.max_results:
                    break
            if stopped_early:
                break

        audit.log(ip=ip, action="search", pattern=body.pattern[:200],
                  hits=len(hits), skipped_outside=skipped)
        return {"pattern": body.pattern, "count": len(hits), "hits": hits,
                "scanned": scanned, "skipped_outside": skipped,
                "truncated": stopped_early}

    # ------------------------------------------------------------------ selftest
    @app.api_route("/selftest", methods=["GET", "POST"])
    async def selftest(ip: str = Depends(require_token)) -> dict[str, Any]:
        """Prove, on this machine, whether commands are actually confined.

        Two probes that need a file outside the jail:
          * read a canary file the server drops in the host temp dir
          * write a file into the host temp dir and check the host sees it
        Both are decided by the host, not by the command's exit code, so a
        permission error can never look like confinement.
        """
        import secrets as _secrets
        import tempfile

        is_windows = os.name == "nt"
        host_tmp = Path(tempfile.gettempdir())
        name = f"folderhost-probe-{_secrets.token_hex(6)}"
        secret = host_tmp / f"{name}.secret"
        marker = host_tmp / f"{name}.written"
        checks: list[dict[str, Any]] = []
        try:
            secret.write_text("CANARY-CONTENT", encoding="utf-8")
            read_cmd = f'type "{secret}"' if is_windows else f'cat "{secret}"'
            read_probe = executor.run(
                cmd=read_cmd, cwd=ws_root(), root=ws_root(), timeout=15,
                max_output=4096, sandbox=config.sandbox_resolved,
                network=config.sandbox_net,
            )
            checks.append({
                "probe": "read_outside",
                "confined": "CANARY-CONTENT" not in read_probe.stdout,
                "detail": read_cmd.replace(str(host_tmp), "<host-tmp>"),
            })

            write_probe = executor.run(
                cmd=f'echo pwned > "{marker}"', cwd=ws_root(), root=ws_root(),
                timeout=15, max_output=4096, sandbox=config.sandbox_resolved,
                network=config.sandbox_net,
            )
            checks.append({
                "probe": "write_outside",
                "confined": not marker.exists(),
                "detail": f"echo pwned > <host-tmp>/{marker.name} "
                          f"(exit {write_probe.exit_code})",
            })
        finally:
            for path in (secret, marker):
                try:
                    path.unlink()
                except OSError:
                    pass

        confined = all(check["confined"] for check in checks)
        audit.log(ip=ip, action="selftest", sandbox=config.sandbox_resolved,
                  confined=confined)
        return {
            "sandbox": config.sandbox_resolved,
            # The one production signal that overrides every other control.
            "elevated": reliability.is_elevated(),
            "browser": _browser_report(config),
            "profile": profiles.describe(
                config.profile,
                profiles.current_probe(sandbox=config.sandbox_resolved),
                dict(os.environ)),
            "isolation_note": ("running with administrator rights: a command "
                               "through /exec can change anything on this machine"
                               if reliability.is_elevated() else
                               "running as a normal user account"),
            "confined": confined,
            "checks": checks,
            "note": (
                "Commands are confined to the folder." if confined else
                "Commands can reach files outside the folder. Use bubblewrap "
                "(Linux) or the Docker image if that is not what you want."
            ),
        }

    # -------------------------------------------------------------- approvals
    @app.get("/ui")
    async def widget() -> HTMLResponse:
        """The floating approval widget.  No token: it asks for one itself."""
        if not config.ui:
            raise HTTPException(404, "the widget is off (FOLDERHOST_UI=0)")
        page = Path(__file__).parent / "assets" / "ui.html"
        if not page.is_file():
            raise HTTPException(404, "ui.html is missing from this install")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    @app.get("/studio")
    async def studio() -> HTMLResponse:
        """The dashboard.  No token: the page asks for one itself."""
        page = Path(__file__).parent / "assets" / "studio.html"
        if not page.is_file():
            raise HTTPException(404, "studio.html is missing from this install")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    @app.post("/approvals")
    async def list_approvals(ip: str = Depends(require_token)) -> dict[str, Any]:
        return {
            "pending": queue.pending(),
            "rules": queue.rules(),
            # Who exists, and what each role may do.  Names and capabilities
            # only - a token never leaves the server.
            "roles": {role: sorted(caps)
                      for role, caps in sorted(auth.ROLE_CAPABILITIES.items())},
            "identities": book.identities(),
        }

    # --------------------------------------------------------------- uploads
    def _upload_error(exc) -> HTTPException:
        code = getattr(exc, "code", "request")
        status = {"unknown": 404, "offset": 409, "size": 409, "hash": 409,
                  "state": 409}.get(code, 400)
        return HTTPException(status, str(exc))

    @app.post("/uploads")
    async def upload_begin(body: UploadBeginRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        """Start a resumable upload. The destination is written once, at finish."""
        if not config.uploads:
            raise HTTPException(404, "uploads are off (FOLDERHOST_UPLOADS=0)")
        try:
            guard.check()
        except reliability.ReliabilityError as exc:
            raise HTTPException(507, str(exc)) from exc
        try:
            return uploads.begin(ws_root(), body.path, size=body.size,
                                 sha256=body.sha256, agent=_who())
        except uploads.UploadError as exc:
            raise _upload_error(exc) from exc

    @app.post("/uploads/chunk")
    async def upload_chunk(body: UploadChunkRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            data = base64.b64decode(body.data, validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, f"data is not base64: {exc}") from exc
        if len(data) > config.max_file_write:
            raise HTTPException(
                413, f"chunk is {len(data)} bytes, over "
                     f"FOLDERHOST_MAX_FILE_WRITE ({config.max_file_write})")
        try:
            return uploads.chunk(ws_root(), body.upload_id, body.offset, data)
        except uploads.UploadError as exc:
            raise _upload_error(exc) from exc

    @app.post("/uploads/stat")
    async def upload_stat(body: UploadRef,
                          ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            return uploads.stat(ws_root(), body.upload_id)
        except uploads.UploadError as exc:
            raise _upload_error(exc) from exc

    @app.post("/uploads/finish")
    async def upload_finish(body: UploadRef,
                            ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            guard.check()
        except reliability.ReliabilityError as exc:
            raise HTTPException(507, str(exc)) from exc
        info = uploads.stat(ws_root(), body.upload_id) if config.uploads else {}
        who = _who()
        try:
            locks.check(str(info.get("path") or ""), who)
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc
        try:
            result = uploads.finish(ws_root(), body.upload_id)
        except uploads.UploadError as exc:
            raise _upload_error(exc) from exc
        audit.log(ip=ip, action="upload", path=result.get("path"),
                  bytes=result.get("bytes"), agent=who)
        return result

    @app.post("/uploads/abort")
    async def upload_abort(body: UploadRef,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            return uploads.abort(ws_root(), body.upload_id)
        except uploads.UploadError as exc:
            raise _upload_error(exc) from exc

    @app.post("/uploads/pending")
    async def upload_pending(ip: str = Depends(require_token)) -> dict[str, Any]:
        return {"uploads": uploads.list_pending(ws_root())}

    # ----------------------------------------------------------- reliability
    @app.post("/orphans")
    async def list_orphans(ip: str = Depends(require_token)) -> dict[str, Any]:
        """What was running when the server last stopped, and what still is."""
        return {"orphans": journal.reconcile(),
                "note": "nothing is killed automatically: a reused pid would make "
                        "that a way to kill an unrelated process"}

    @app.post("/backups")
    async def list_backups(ip: str = Depends(require_token)) -> dict[str, Any]:
        return backup_for().as_dict()

    @app.post("/backup")
    async def make_backup(ip: str = Depends(require_token)) -> dict[str, Any]:
        """A tar.gz of this workspace, excluding state and dependencies."""
        try:
            result = await asyncio.to_thread(backup_for().create)
        except OSError as exc:
            raise HTTPException(400, f"cannot write the backup: {exc}") from exc
        audit.log(ip=ip, action="backup", name=result["name"],
                  bytes=result["bytes"], agent=_who())
        return result

    @app.post("/backup/delete")
    async def delete_backup(body: BackupRef,
                            ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            return {"name": body.name, "deleted": backup_for().delete(body.name)}
        except reliability.ReliabilityError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/quota")
    async def quota(ip: str = Depends(require_token)) -> dict[str, Any]:
        return guard.as_dict()

    # ------------------------------------------------------------------- jobs
    def _who() -> str:
        return agents.CURRENT_AGENT.get() or "owner"

    @app.post("/jobs")
    async def add_job(body: JobAddRequest,
                      ip: str = Depends(require_token)) -> dict[str, Any]:
        """Put work in the queue.  It survives a restart."""
        if not config.jobs:
            raise HTTPException(404, "the job queue is off (FOLDERHOST_JOBS=0)")
        try:
            job = queue_jobs.add(body.title, body.payload, body.id,
                                 body.owner)
        except jobs_module.JobError as exc:
            raise HTTPException(400, str(exc)) from exc
        audit.log(ip=ip, action="job_add", id=job.id, agent=_who())
        return {"job": job.as_dict()}

    @app.post("/jobs/list")
    async def list_jobs(body: JobListRequest,
                        ip: str = Depends(require_token)) -> dict[str, Any]:
        return {"jobs": [j.as_dict() for j in queue_jobs.list(body.state,
                                                               body.owner)],
                "stats": queue_jobs.stats()}

    @app.post("/jobs/claim")
    async def claim_job(body: JobClaimRequest,
                        ip: str = Depends(require_token)) -> dict[str, Any]:
        """Take exactly one queued job, under a lease that expires."""
        if not config.jobs:
            raise HTTPException(404, "the job queue is off (FOLDERHOST_JOBS=0)")
        job = queue_jobs.claim(_who(), body.lease_s)
        if job is not None:
            audit.log(ip=ip, action="job_claim", id=job.id, agent=_who())
        return {"job": job.as_dict() if job else None,
                "stats": queue_jobs.stats()}

    @app.post("/jobs/complete")
    async def complete_job(body: JobDoneRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            job = queue_jobs.complete(body.id, _who(), body.result)
        except jobs_module.JobError as exc:
            raise HTTPException(400, str(exc)) from exc
        audit.log(ip=ip, action="job_complete", id=job.id, agent=_who())
        return {"job": job.as_dict()}

    @app.post("/jobs/fail")
    async def fail_job(body: JobFailRequest,
                       ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            job = queue_jobs.fail(body.id, _who(), body.error, body.retry)
        except jobs_module.JobError as exc:
            raise HTTPException(400, str(exc)) from exc
        audit.log(ip=ip, action="job_fail", id=job.id, agent=_who(),
                  retry=body.retry)
        return {"job": job.as_dict()}

    @app.post("/jobs/release")
    async def release_job(body: JobReleaseRequest,
                          ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            job = queue_jobs.release(body.id, _who())
        except jobs_module.JobError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"job": job.as_dict()}

    @app.post("/tools")
    async def list_tools(ip: str = Depends(require_token)) -> dict[str, Any]:
        """The closed catalogue.  There is no tool that takes a command."""
        listed = tools.catalogue()
        for plugin in plugin_tools:
            ok, reason = tools.available(plugin)
            listed.append({"name": plugin.name, "summary": plugin.summary,
                           "kind": plugin.kind, "available": ok,
                           "reason": reason, "plugin": True})
        return {"tools": listed, "plugins": plugin_problems,
                "root": relpath(ws_root(), ws_root())}

    @app.post("/tool")
    async def run_tool(body: ToolRequest, request: Request,
                       ip: str = Depends(require_token)) -> dict[str, Any]:
        tool = tool_table.get(body.name)
        if tool is None:
            raise HTTPException(404, f"unknown tool: {body.name} (see POST /tools)")
        if tool.kind == "mutate":
            identity = getattr(request.state, "identity", None)
            if identity is not None and not identity.can("exec"):
                raise HTTPException(403, f"{identity.name} ({identity.role}) "
                                         f"cannot run a mutating tool")
            # Anything that changes the working tree asks first.
            await require_approval("tool", f"{body.name} {body.args}", ip,
                                   body.name)
        try:
            if tool.name in tools.BY_NAME:
                result = await asyncio.to_thread(tools.run, body.name, body.args,
                                                 ws_root())
            else:
                result = await asyncio.to_thread(_run_plugin, tool, body.args)
        except tools.ToolError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.name == "ports" and result.get("ok"):
            result["sockets"] = tools.summarise_ports(result.get("output", ""))
        if body.name in ("docker.ps", "pm2.list"):
            result["items"] = [tools.as_json(line) for line in
                               (result.get("output") or "").splitlines() if line.strip()]
        audit.log(ip=ip, action="tool", tool=body.name, agent=agents.CURRENT_AGENT.get(),
                  exit_code=result.get("exit_code"))
        return result

    @app.post("/audit")
    async def read_audit(body: AuditRequest,
                         ip: str = Depends(require_token)) -> dict[str, Any]:
        """The tail of the audit log, newest last.

        Owner-only on purpose: it is the record of what everybody did, and a
        command line - even redacted - is not something every role needs.
        """
        path = config.audit_log
        if not path:
            return {"entries": [], "enabled": False, "path": None,
                    "note": "FOLDERHOST_AUDIT_LOG is unset; nothing is recorded"}
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise HTTPException(400, f"cannot read the audit log: {exc}") from exc
        records: list[dict] = []
        for line in text.splitlines()[-body.lines * 4:]:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if body.action and record.get("action") != body.action:
                continue
            records.append(record)
        return {"entries": records[-body.lines:], "enabled": True,
                "path": str(path)}

    @app.post("/workspaces")
    async def list_workspaces(ip: str = Depends(require_token)) -> dict[str, Any]:
        current = CURRENT_WORKSPACE.get() or spaces.default
        return {"workspaces": spaces.list(), "default": spaces.default_id,
                "current": current.id, "skipped": spaces.skipped}

    # -------------------------------------------------------------------- MCP
    @app.post("/mcp")
    async def mcp_endpoint(request: Request,
                           ip: str = Depends(require_token)) -> JSONResponse:
        """Model Context Protocol over Streamable HTTP.

        One JSON-RPC message per POST; the response comes back in the same
        connection.  No event stream - a client that wants one gets 405 with
        Allow: POST rather than a stream that never sends.
        """
        if not config.mcp:
            raise HTTPException(404, "MCP over HTTP is off (FOLDERHOST_MCP=0)")
        token = extract_token(request.headers.get("authorization"),
                              request.headers.get("x-folderhost-token")) or ""
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(mcp_http.McpHttp.error(None, mcp_http.PARSE_ERROR,
                                                       "body must be JSON"),
                                status_code=400)
        if isinstance(body, list):
            return JSONResponse(mcp_http.McpHttp.error(
                None, mcp_http.INVALID_REQUEST, "batch requests are not supported"),
                status_code=400)
        try:
            result = await mcp.ahandle(
                body, token,
                is_cancelled=request.is_disconnected,
                capabilities=spaces.effective_capabilities(
                    request.state.identity.role, request.state.workspace))
        except mcp_http.McpError as exc:
            return JSONResponse(mcp_http.McpHttp.error(body.get("id"), exc.code,
                                                       exc.message))
        if result is None:
            return JSONResponse({}, status_code=202)
        return JSONResponse(result)

    @app.get("/mcp")
    async def mcp_stream() -> JSONResponse:
        # Honest about what this transport does not do.
        return JSONResponse({"detail": "this endpoint accepts POST only; the "
                                       "server-sent event stream is not implemented"},
                            status_code=405, headers={"Allow": "POST, DELETE"})

    @app.delete("/mcp")
    async def mcp_close() -> JSONResponse:
        return JSONResponse({}, status_code=204)

    # ------------------------------------------------------------------ OAuth
    @app.get("/oauth/authorize")
    async def oauth_authorize(request: Request):
        """The consent step for clients that cannot use client credentials."""
        if not auth_server.enabled:
            raise HTTPException(404, "the authorization-code flow is off "
                                     "(FOLDERHOST_OAUTH_CLIENTS and "
                                     "FOLDERHOST_OAUTH_REDIRECT_URIS)")
        try:
            url = await auth_server.authorize(dict(request.query_params))
        except mcp_auth.AuthorizationError as exc:
            target = auth_server.error_redirect(dict(request.query_params), exc.error)
            if target:
                return RedirectResponse(target, status_code=302)
            return JSONResponse(exc.as_dict(), status_code=exc.status_code)
        return RedirectResponse(url, status_code=302)

    @app.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        """Client credentials only.  No consent screen, no refresh token."""
        if not issuer.enabled:
            raise HTTPException(404, "no OAuth clients are configured "
                                     "(FOLDERHOST_OAUTH_CLIENTS)")
        # Parsed by hand: python-multipart is one more dependency for one
        # content type, and this endpoint accepts only two shapes.
        raw = await request.body()
        ctype = (request.headers.get("content-type") or "").lower()
        try:
            if "json" in ctype:
                fields = json.loads(raw.decode("utf-8", "replace") or "{}")
            else:
                fields = {k: v[0] for k, v in
                          parse_qs(raw.decode("utf-8", "replace")).items()}
        except (ValueError, UnicodeDecodeError):
            fields = {}
        if not isinstance(fields, dict):
            fields = {}
        grant = fields.get("grant_type") or ""
        if grant == "authorization_code":
            if not auth_server.enabled:
                return JSONResponse({"error": "unsupported_grant_type",
                                     "error_description": "the authorization-code "
                                                          "flow is off"}, status_code=400)
            try:
                issued = auth_server.exchange(
                    str(fields.get("code") or ""),
                    str(fields.get("code_verifier") or ""),
                    str(fields.get("redirect_uri") or ""),
                    str(fields.get("client_id") or ""))
            except mcp_auth.AuthorizationError as exc:
                audit.log(ip=client_ip(request), action="oauth_code_denied",
                          error=exc.error)
                return JSONResponse(exc.as_dict(), status_code=exc.status_code,
                                    headers={"Cache-Control": "no-store"})
            audit.log(ip=client_ip(request), action="oauth_code_issued",
                      client=fields.get("client_id"))
            return JSONResponse(issued, headers={"Cache-Control": "no-store"})
        if grant != "client_credentials":
            return JSONResponse({"error": "unsupported_grant_type",
                                 "error_description": "client_credentials or "
                                                      "authorization_code"},
                                status_code=400)
        issued = issuer.issue(str(fields.get("client_id") or ""),
                              str(fields.get("client_secret") or ""))
        if issued is None:
            audit.log(ip=client_ip(request), action="oauth_denied",
                      client=fields.get("client_id"))
            return JSONResponse({"error": "invalid_client"}, status_code=401,
                                headers={"WWW-Authenticate": "Basic"})
        audit.log(ip=client_ip(request), action="oauth_issued",
                  client=fields.get("client_id"))
        return JSONResponse(issued, headers={"Cache-Control": "no-store"})

    @app.get("/.well-known/oauth-authorization-server")
    async def oauth_metadata(request: Request) -> dict[str, Any]:
        base = config.public_url or str(request.base_url).rstrip("/")
        return issuer.metadata(base, authorization_code=auth_server.enabled)

    @app.post("/tokens")
    async def list_tokens(ip: str = Depends(require_token)) -> dict[str, Any]:
        """Who holds a credential, what it may do, and how long it has left."""
        return {"identities": book.identities(), "revoked": book.revoked,
                "ttl_s": book.ttl_s,
                "expires_in_s": (int(round(book.issued_at + book.ttl_s - time.time()))
                                 if book.ttl_s else None)}

    @app.post("/revoke")
    async def revoke(body: RevokeRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        """Kill one token now, without a restart and without touching the rest."""
        if not book.revoke(body.name):
            raise HTTPException(404, f"no such identity: {body.name}")
        audit.log(ip=ip, action="revoke", name=body.name)
        return {"name": body.name, "revoked": True, "revoked_now": book.revoked}

    @app.post("/decide")
    async def decide(body: DecideRequest, request: Request,
                     ip: str = Depends(require_token)) -> dict[str, Any]:
        if not queue.may_decide(ip):
            raise HTTPException(403, "this address may not approve requests "
                                     "(FOLDERHOST_APPROVAL_IPS)")
        identity = getattr(request.state, "identity", None)
        who = identity.name if identity else "owner"
        if queue.requester(body.id) == who:
            # The whole point of the gate is that somebody else looks at it.
            audit.log(ip=ip, action="self_approval_refused", id=body.id,
                      agent=who)
            raise HTTPException(403, f"{who} cannot approve its own request")
        applied = queue.decide(body.id, body.allow, ip)
        audit.log(ip=ip, action="approval_decide", id=body.id,
                  allow=body.allow, applied=applied)
        return {"id": body.id, "allow": body.allow, "applied": applied}

    @app.post("/patch")
    async def patch_file(body: PatchRequest, request: Request,
                         ip: str = Depends(require_token)) -> dict[str, Any]:
        """Replace exact text in a file, refusing to guess.

        One line change should not mean shipping the whole file back, and it
        should not silently hit the wrong occurrence: a patch that matches
        nothing, or more places than the caller allowed for, changes nothing.
        """
        path = jail(body.path)
        if not path.is_file():
            raise HTTPException(404, f"not a file: {body.path}")
        who = getattr(request.state, "agent", "owner")
        try:
            guard.check()
        except reliability.ReliabilityError as exc:
            raise HTTPException(507, str(exc)) from exc
        try:
            locks.check(relpath(ws_root(), path), who)
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc

        try:
            with open_read(path) as fh:
                text = fh.read(config.max_read).decode("utf-8", "replace")
        except OSError as exc:
            raise HTTPException(400, f"cannot read {body.path}: {exc}") from exc

        found = text.count(body.old)
        if found == 0:
            raise HTTPException(
                409, f"{body.path} does not contain that text; nothing changed"
            )
        if found > 1 and body.count != 0:
            raise HTTPException(
                409,
                f"{body.path} contains that text {found} times; pass count: 0 to "
                "replace all of them, or more context to make it unique",
            )

        updated = text.replace(body.old, body.new) if body.count == 0 else \
            text.replace(body.old, body.new, body.count)

        if body.if_mtime_ns is not None:
            current_ns = int(path.stat().st_mtime_ns)
            if current_ns != int(body.if_mtime_ns):
                raise HTTPException(
                    409,
                    f"{body.path} changed since you read it: mtime_ns is "
                    f"{current_ns}, you sent {body.if_mtime_ns}",
                )
        history_for().snapshot(path, who)
        try:
            with open_write(path) as fh:
                fh.write(updated.encode("utf-8"))
        except OSError as exc:
            raise HTTPException(400, f"cannot write {body.path}: {exc}") from exc

        after = path.stat()
        audit.log(ip=ip, action="patch", path=relpath(ws_root(), path),
                  replacements=found if body.count == 0 else min(found, body.count))
        return {
            "path": relpath(ws_root(), path),
            "replacements": found if body.count == 0 else min(found, body.count),
            "bytes_written": len(updated.encode("utf-8")),
            "mtime_ns": int(after.st_mtime_ns),
        }

    @app.post("/stat")
    async def stat_path(body: StatRequest,
                        ip: str = Depends(require_token)) -> dict[str, Any]:
        """Size and version of a path, without shipping its contents."""
        path = jail(body.path)
        info = {"path": relpath(ws_root(), path), "exists": path.exists()}
        if info["exists"]:
            try:
                st = path.stat()
            except OSError as exc:
                raise HTTPException(400, f"cannot stat {body.path}: {exc}") from exc
            info.update({
                "is_dir": path.is_dir(),
                "is_file": path.is_file(),
                "symlink": path.is_symlink(),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "mtime_ns": int(st.st_mtime_ns),
            })
        else:
            info.update({"is_dir": False, "is_file": False, "symlink": False,
                         "size": 0, "mtime": 0, "mtime_ns": 0})
        return info

    # ----------------------------------------------------------------- safety
    @app.post("/trash")
    async def list_trash(ip: str = Depends(require_token)) -> dict[str, Any]:
        entries = trash_for().list()
        return {"entries": entries, "enabled": trash_for().enabled,
                "bytes": sum(int(e.get("bytes") or 0) for e in entries)}

    @app.post("/restore")
    async def restore(body: RestoreRequest,
                      ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            entry = trash_for().restore(body.id, body.overwrite)
        except KeyError as exc:
            raise HTTPException(404, f"no such trash entry: {body.id}") from exc
        except FileExistsError as exc:
            raise HTTPException(409, f"{exc}; pass overwrite=true to replace it") from exc
        except (OSError, FileNotFoundError) as exc:
            raise HTTPException(400, str(exc)) from exc
        audit.log(ip=ip, action="restore", path=entry["path"], id=body.id)
        return {"id": body.id, "path": entry["path"], "restored": True}

    @app.post("/purge")
    async def purge(body: PurgeRequest,
                    ip: str = Depends(require_token)) -> dict[str, Any]:
        """The only irreversible route.  It says so in the name."""
        if body.all:
            result = trash_for().purge_all()
            audit.log(ip=ip, action="purge_all", **result)
            return result
        if not body.id:
            raise HTTPException(400, "pass an id, or all: true")
        try:
            result = trash_for().purge(body.id)
        except KeyError as exc:
            raise HTTPException(404, f"no such trash entry: {body.id}") from exc
        audit.log(ip=ip, action="purge", id=body.id)
        return result

    @app.post("/history")
    async def list_history(body: HistoryRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        return {"path": relpath(ws_root(), path),
                "versions": history_for().list(path), "enabled": history_for().enabled,
                "keep": history_for().keep}

    @app.post("/revert")
    async def revert(body: RevertRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        path = jail(body.path)
        who = agents.CURRENT_AGENT.get() or "owner"
        try:
            locks.check(relpath(ws_root(), path), who)
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc
        try:
            result = history_for().revert(path, body.id, who)
        except KeyError as exc:
            raise HTTPException(404, f"no such version: {body.id}") from exc
        audit.log(ip=ip, action="revert", path=result["path"], id=body.id)
        return result

    # ------------------------------------------------------------------ locks
    @app.post("/lock")
    async def lock_path(body: LockRequest, ip: str = Depends(require_token)) -> dict[str, Any]:
        name = lock_name(body.path)
        who = agents.CURRENT_AGENT.get() or "owner"
        try:
            lock = locks.acquire(name, who, body.ttl_s, body.note)
        except agents.Locked as exc:
            raise HTTPException(423, str(exc)) from exc
        audit.log(ip=ip, action="lock", path=lock.path, ttl_s=lock.ttl_s)
        return lock.as_dict()

    @app.post("/unlock")
    async def unlock_path(body: UnlockRequest,
                          ip: str = Depends(require_token)) -> dict[str, Any]:
        path = lock_name(body.path)
        who = agents.CURRENT_AGENT.get() or "owner"
        released = locks.release(path, who)
        audit.log(ip=ip, action="unlock", path=path, released=released)
        return {"path": path, "released": released}

    @app.post("/locks")
    async def list_locks(ip: str = Depends(require_token)) -> dict[str, Any]:
        return {"locks": locks.list(), "enabled": locks.enabled,
                "ttl_s": locks.default_ttl, "agent": agents.CURRENT_AGENT.get()}

    # ------------------------------------------------------- long-running jobs
    @app.post("/spawn")
    async def spawn(body: SpawnRequest,
                    ip: str = Depends(require_token)) -> dict[str, Any]:
        """Start a command detached and return at once.

        ``/exec`` waits for its command and kills the tree afterwards, which is
        why a dev server cannot survive it.  Here stdout/stderr go to a log
        file, so no pipe outlives the request.
        """
        try:
            guard.check()
        except reliability.ReliabilityError as exc:
            raise HTTPException(507, str(exc)) from exc
        if not config.allow_spawn:
            # Fail before asking for a click: there is nothing to approve.
            raise HTTPException(403, "spawning is disabled on this server "
                                     "(FOLDERHOST_ALLOW_SPAWN=0)")
        cwd = jail(body.cwd)
        if not cwd.is_dir():
            raise HTTPException(400, f"cwd is not a directory: {body.cwd}")
        await require_approval(
            "spawn", f"{body.cmd}  (cwd {relpath(ws_root(), cwd)})", ip, body.cmd
        )
        try:
            item = await asyncio.to_thread(
                registry.start, body.cmd, cwd, body.name, body.env, config.shell
            )
        except processes.SpawnDisabled as exc:
            raise HTTPException(403, str(exc)) from exc
        except processes.TooManyProcesses as exc:
            raise HTTPException(429, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        journal.remember(reliability.SpawnRecord(
            id=item.id, pid=item.pid, name=item.name, cmd=item.cmd,
            cwd=str(item.cwd), started_at=item.started_at,
            workspace=(CURRENT_WORKSPACE.get().id if CURRENT_WORKSPACE.get() else ""),
        ))
        audit.log(ip=ip, action="spawn", id=item.id, pid=item.pid,
                  cmd=body.cmd[:300], cwd=relpath(ws_root(), cwd))
        return item.as_dict()

    @app.post("/running")
    async def list_running(ip: str = Depends(require_token)) -> dict[str, Any]:
        """Commands executing right now.  /processes only knows about spawns."""
        now = time.time()
        return {"running": [{**job, "age_s": round(now - job["started_at"], 1)}
                            for job in inflight.values()],
                "max_concurrency": config.max_concurrency}

    @app.post("/processes")
    async def list_processes(ip: str = Depends(require_token)) -> dict[str, Any]:
        return {"processes": registry.list(),
                "max": registry.max_processes,
                "enabled": registry.enabled,
                "ttl_s": registry.ttl_s,
                "log_bytes": registry.log_bytes}

    @app.post("/kill")
    async def kill_process(body: KillRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(registry.kill, body.id, body.force)
        except processes.UnknownProcess as exc:
            raise HTTPException(404, f"unknown process id: {body.id}") from exc
        audit.log(ip=ip, action="kill", id=body.id, killed=result["killed"])
        return result

    @app.post("/logs")
    async def process_logs(body: LogsRequest,
                           ip: str = Depends(require_token)) -> dict[str, Any]:
        limit = min(body.max_bytes or config.spawn_log_bytes,
                    config.spawn_log_bytes)
        try:
            return registry.read_log(body.id, limit, body.tail)
        except processes.UnknownProcess as exc:
            raise HTTPException(404, f"unknown process id: {body.id}") from exc

    # ------------------------------------------------------------------ misc
    def _bump(delta: int) -> None:
        nonlocal running
        running += delta

    # A spawned process must not outlive the server that tracks it: the
    # registry is in memory, so an orphan would be unkillable through the API.
    app.router.add_event_handler("shutdown", registry.shutdown)
    app.router.add_event_handler("shutdown", queue.clear)

    # ---- /api/v2: the same surface under a version prefix -----------------
    # Additive on purpose.  Every path that worked before still works at its
    # old address, so a client upgrades when it wants to, not when we do.
    for route in list(app.routes):
        if isinstance(route, APIRoute) and not route.path.startswith("/api/v2"):
            app.add_api_route(
                "/api/v2" + route.path,
                route.endpoint,
                methods=sorted(route.methods),
                name=f"{route.name}_v2",
                response_model=route.response_model,
                include_in_schema=False,
            )

    return app


def _run_plugin(tool, args: dict) -> dict:
    """Run a declared plugin tool: fixed argv, no shell, from the workspace."""
    import subprocess as _sp
    import time as _time
    argv = tool.build(args or {})
    started = _time.monotonic()
    try:
        completed = _sp.run(argv, stdin=_sp.DEVNULL, stdout=_sp.PIPE,
                            stderr=_sp.PIPE, timeout=tool.timeout, check=False,
                            shell=False)
    except _sp.TimeoutExpired:
        return {"name": tool.name, "ok": False, "timed_out": True,
                "output": f"{tool.name} did not finish within {tool.timeout}s",
                "duration_ms": int((_time.monotonic() - started) * 1000)}
    out = completed.stdout.decode("utf-8", "replace")
    err = completed.stderr.decode("utf-8", "replace")
    return {"name": tool.name, "ok": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": out if completed.returncode == 0 else out + err,
            "duration_ms": int((_time.monotonic() - started) * 1000),
            "argv": argv, "plugin": True}


def _browser_report(config) -> dict:
    """What an agent should drive for a screenshot, and whether it can.

    Reported rather than assumed: a wrong FOLDERHOST_BROWSER stays visible as
    a wrong path, instead of being silently replaced by whatever else was found.
    """
    configured = getattr(config, "browser", "") or ""
    path = configured or resolve_browser(None)
    if not path:
        return {"path": "", "source": "none", "usable": False,
                "hint": "set FOLDERHOST_BROWSER to msedge.exe, chrome.exe or "
                        "chromium, or install one"}
    usable = Path(path).is_file()
    return {
        "path": path,
        "source": "FOLDERHOST_BROWSER" if configured else "detected",
        "usable": usable,
        **({} if usable else {"hint": "FOLDERHOST_BROWSER points at a file that "
                                       "is not there"}),
    }


def _sha256_of(path: Path) -> str:
    """The hash of a file's bytes.

    An absent file hashes as empty, which is what a zero-length file hashes as
    - so "create this file if nobody else has" is expressible with the same
    field, rather than needing a separate flag.
    """
    import hashlib
    if not path.exists():
        return hashlib.sha256(b"").hexdigest()
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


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
