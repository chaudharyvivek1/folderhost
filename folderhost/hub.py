"""A hub for several folderhost instances.

Each computer runs its own instance behind its own tunnel. The hub makes them
one address: it holds a registry of devices, forwards a request to the one you
name, and tells you which are reachable.

Everything outbound goes through :mod:`folderhost.hubnet`, so a probe, a health
check, a version check and a forwarded request are validated by the same policy.
Everything inbound goes through :mod:`folderhost.hubauth`, so an agent that may
forward a request cannot also register a device.

Deliberately small:

* **A JSON file, not a database.** A list of devices does not justify SQLite.
* **Devices are dialled, not dialling.** No inbound port beyond the tunnel the
  device already has, and no long-lived connection to supervise. The cost: a
  device that is down fails at request time instead of vanishing from a socket.
* **The hub is a credential vault.** Every device token is stored here, so the
  registry is written ``0600`` on POSIX and given an explicit ACL on Windows, and
  no route ever returns a token.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import envfile, hubauth, hubnet

VERSION = "1.18.0"

#: How long a health answer is trusted before the device is asked again.
HEALTH_TTL = 5.0

#: Health checks running at once, however many devices there are.
MAX_PROBES = 16

#: Forwards one identity may have in flight before the hub pushes back.
MAX_INFLIGHT_PER_IDENTITY = 4

#: One pool for every Hub in the process, so the ceiling is on the process and
#: not on the number of objects somebody happened to construct.
_PROBE_POOL: ThreadPoolExecutor | None = None
_PROBE_POOL_LOCK = threading.Lock()


def probe_pool() -> ThreadPoolExecutor:
    global _PROBE_POOL
    with _PROBE_POOL_LOCK:
        if _PROBE_POOL is None:
            _PROBE_POOL = ThreadPoolExecutor(max_workers=MAX_PROBES,
                                             thread_name_prefix="hub-probe")
        return _PROBE_POOL


class DeviceError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# .env
# --------------------------------------------------------------------------- #
def load_env(paths: list[Path] | None = None) -> list[Path]:
    """Fill ``os.environ`` from ``.env`` files, without overriding it.

    Precedence, highest first: the process environment, then each file in the
    order given. That is the order an operator expects - an exported variable
    beats a file, and a file beats a default - and it is the same rule the main
    server follows.

    Returns the files that were read, so startup can say which ones it used
    without printing a single value from them.
    """
    candidates = paths or [Path.cwd() / ".env",
                           Path(__file__).resolve().parent.parent / ".env"]
    used: list[Path] = []
    for path in candidates:
        if not path.is_file():
            continue
        for key, value in envfile.read(path).items():
            if key not in os.environ:
                os.environ[key] = value
        used.append(path)
    return used


# --------------------------------------------------------------------------- #
# the registry
# --------------------------------------------------------------------------- #
@dataclass
class Device:
    id: str
    url: str
    token: str
    label: str = ""
    added_at: float = field(default_factory=time.time)
    # Not persisted: filled in by the probe.
    online: bool | None = None
    version: str = ""
    checked_at: float = 0.0
    error: str = ""
    #: Set when the stored URL no longer satisfies the destination policy.
    invalid: str = ""

    def as_dict(self, reveal: bool = False) -> dict:
        data = {
            "id": self.id,
            "label": self.label or self.id,
            "url": self.url,
            "online": self.online,
            "version": self.version,
            "checked_at": self.checked_at,
            "error": self.error or self.invalid,
            "valid": not self.invalid,
        }
        # A token is never in a response. Even the hub's own owner reads it
        # from the file, not from an API call.
        if reveal:
            data["token"] = self.token
        return data


class Registry:
    """Devices on disk, plus their last health answer in memory."""

    def __init__(self, path: Path | None, policy: hubnet.Policy | None = None) -> None:
        self.path = Path(path) if path else None
        self.policy = policy or hubnet.Policy()
        self._devices: dict[str, Device] = {}
        self._lock = threading.RLock()
        self._load()

    # ---------------------------------------------------------------- storage
    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for entry in raw.get("devices", []) if isinstance(raw, dict) else []:
            try:
                device = Device(id=str(entry["id"]), url=str(entry["url"]).rstrip("/"),
                                token=str(entry["token"]),
                                label=str(entry.get("label") or ""),
                                added_at=float(entry.get("added_at") or time.time()))
            except (KeyError, TypeError, ValueError):
                continue
            # A device registered before the policy existed is re-checked now,
            # and kept rather than deleted: the operator needs to see why.
            try:
                device.url = hubnet.validate(device.url, self.policy).url
            except hubnet.DestinationError as exc:
                device.invalid = str(exc)
            self._devices[device.id] = device

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"devices": [
            {"id": d.id, "url": d.url, "token": d.token, "label": d.label,
             "added_at": d.added_at}
            for d in self._devices.values()
        ]}
        tmp = self.path.with_suffix(".tmp")
        # 0600 before the secret goes in, not after.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, self.path)
        self._protect(tmp.parent / self.path.name)

    def _protect(self, path: Path) -> None:
        """An explicit ACL on Windows, where ``0o600`` means nothing."""
        if os.name != "nt":
            return
        user = os.environ.get("USERNAME") or ""
        if not user:
            return
        try:
            subprocess.run(
                ["icacls", str(path), "/inheritance:r",
                 "/grant:r", f"{user}:F", "/grant:r", "SYSTEM:F"],
                capture_output=True, timeout=10, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    # ------------------------------------------------------------------- read
    def all(self) -> list[Device]:
        with self._lock:
            return sorted(self._devices.values(), key=lambda d: d.id)

    def get(self, device_id: str) -> Device:
        with self._lock:
            device = self._devices.get(device_id)
        if device is None:
            raise DeviceError(f"unknown device: {device_id} "
                              f"(have: {', '.join(sorted(self._devices)) or 'none'})")
        if device.invalid:
            raise DeviceError(f"{device_id} is not usable: {device.invalid}")
        return device

    def __len__(self) -> int:
        with self._lock:
            return len(self._devices)

    # ------------------------------------------------------------------ write
    def upsert(self, device_id: str, url: str, token: str, label: str = "") -> Device:
        device_id = (device_id or "").strip()
        token = (token or "").strip()
        if not device_id or not url or not token:
            raise DeviceError("a device needs an id, a url and a token")
        try:
            canonical = hubnet.validate(url, self.policy).url
        except hubnet.DestinationError as exc:
            raise DeviceError(str(exc)) from exc
        with self._lock:
            existing = self._devices.get(device_id)
            device = Device(id=device_id, url=canonical, token=token,
                            label=(label or (existing.label if existing else "")).strip(),
                            added_at=existing.added_at if existing else time.time())
            self._devices[device_id] = device
            self._save()
            return device

    def remove(self, device_id: str) -> bool:
        with self._lock:
            gone = self._devices.pop(device_id, None)
            if gone is not None:
                self._save()
            return gone is not None


# --------------------------------------------------------------------------- #
# the hub
# --------------------------------------------------------------------------- #
class Hub:
    """Registry plus the two things you do with it: probe and forward."""

    def __init__(self, registry: Registry, policy: hubnet.Policy | None = None,
                 timeout: float | None = None) -> None:
        self.registry = registry
        self.policy = policy or registry.policy
        self.timeout = timeout or self.policy.timeout
        #: How a request reaches a device. A test swaps this.
        self.poster = self._post
        self._probe_pool = probe_pool()
        self._inflight: dict[str, int] = {}
        self._inflight_lock = threading.Lock()

    # ------------------------------------------------------------------ probe
    def probe(self, device: Device, force: bool = False) -> Device:
        now = time.time()
        if not force and device.checked_at and now - device.checked_at < HEALTH_TTL:
            return device
        if device.invalid:
            device.online = False
            device.error = device.invalid
            device.checked_at = time.time()
            return device
        try:
            status, body, _ = hubnet.fetch_json(
                device.url + "/healthz", policy=self.policy, method="GET",
                timeout=min(3.0, self.timeout))
            device.online = status == 200 and bool(
                isinstance(body, dict) and body.get("ok"))
            device.error = "" if device.online else f"HTTP {status}"
        except hubnet.DestinationError as exc:
            device.online = False
            device.error = str(exc)
        except TimeoutError as exc:
            device.online = False
            device.error = str(exc)
        device.checked_at = time.time()
        if device.online:
            device.version = self._version(device)
        return device

    def _version(self, device: Device) -> str:
        try:
            status, body, _ = hubnet.fetch_json(
                device.url + "/info", policy=self.policy, body={},
                headers={"Authorization": f"Bearer {device.token}"},
                timeout=min(3.0, self.timeout))
            if status == 200 and isinstance(body, dict):
                return str(body.get("version", ""))
        except (hubnet.DestinationError, TimeoutError):
            pass
        return ""

    def probe_all(self, force: bool = False) -> list[Device]:
        devices = self.registry.all()
        if not devices:
            return []
        # A pool, not a thread per device: 500 devices used to mean 500 threads.
        futures = [self._probe_pool.submit(self.probe, d, force) for d in devices]
        for future in futures:
            try:
                future.result(timeout=10)
            except Exception:  # noqa: BLE001 - one dead device is not a failure
                continue
        return devices

    # ---------------------------------------------------------------- forward
    def route(self, device_id: str, route: str, body: dict,
              identity: str = "") -> dict:
        device = self.registry.get(device_id)
        if not route.startswith("/"):
            route = "/" + route
        with self._inflight_lock:
            running = self._inflight.get(identity, 0)
            if identity and running >= MAX_INFLIGHT_PER_IDENTITY:
                raise DeviceError(
                    f"{identity} already has {running} request(s) in flight "
                    f"(limit {MAX_INFLIGHT_PER_IDENTITY}); wait for one to finish")
            self._inflight[identity] = running + 1
        started = time.monotonic()
        try:
            status, payload = self.poster(device, route, body)
        finally:
            with self._inflight_lock:
                self._inflight[identity] = max(0, self._inflight.get(identity, 1) - 1)
        return {
            "device": device.id,
            "route": route,
            "status": status,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "body": payload,
        }

    def _post(self, device: Device, route: str, body: dict) -> tuple[int, Any]:
        try:
            status, payload, truncated = hubnet.fetch_json(
                device.url + route, policy=self.policy, body=body or {},
                headers={"Authorization": f"Bearer {device.token}"},
                timeout=self.timeout)
        except hubnet.DestinationError as exc:
            raise DeviceError(f"{device.id}: {exc}") from exc
        except TimeoutError as exc:
            # The hub gave up; the device did not. Say which, so a caller knows
            # the work may still be happening.
            raise DeviceError(
                f"{device.id} did not answer within {self.timeout}s; the command "
                "may still be running there") from exc
        if truncated:
            payload = {"truncated": True, "body": payload}
        return status, payload

    def close(self) -> None:
        """Nothing to do: the probe pool is shared and lives with the process."""


# --------------------------------------------------------------------------- #
# the app
# --------------------------------------------------------------------------- #
class RegisterRequest(BaseModel):
    id: str = Field(..., description="A name you will use to address this device.")
    url: str = Field(..., description="The device's tunnel URL, https by default.")
    token: str = Field(..., description="That device's token.")
    label: str = ""


class DeviceRef(BaseModel):
    id: str


class RouteRequest(BaseModel):
    device: str
    route: str
    body: dict = Field(default_factory=dict)


def create_hub_app(registry: Registry, identities, page: Path | None = None,
                   policy: hubnet.Policy | None = None) -> FastAPI:
    """``identities`` is a :class:`HubIdentities`, or a single admin token."""
    if isinstance(identities, str):
        identities = hubauth.HubIdentities([("admin", identities, "admin")])
    hub = Hub(registry, policy)
    app = FastAPI(title="folderhost hub", version=VERSION, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.identities = identities

    def require(capability: str):
        def dependency(request: Request) -> hubauth.HubIdentity:
            header = request.headers.get("authorization") or ""
            presented = header[7:].strip() if header.lower().startswith("bearer ") else ""
            presented = presented or (request.headers.get("x-folderhost-token") or "").strip()
            identity = identities.resolve(presented)
            if identity is None:
                raise HTTPException(401, "hub token required",
                                    headers={"WWW-Authenticate": "Bearer"})
            if not identity.can(capability):
                raise HTTPException(
                    403, f"{identity.name} ({identity.role}) cannot {capability}")
            return identity
        return dependency

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "service": "folderhost-hub", "version": VERSION,
                "devices": len(registry)}

    @app.post("/devices")
    async def register(body: RegisterRequest,
                       identity=Depends(require("register"))) -> dict[str, Any]:
        try:
            device = registry.upsert(body.id, body.url, body.token, body.label)
        except DeviceError as exc:
            raise HTTPException(400, str(exc)) from exc
        await asyncio.to_thread(hub.probe, device, True)
        return {"device": device.as_dict()}

    @app.post("/devices/list")
    async def list_devices(identity=Depends(require("list"))) -> dict[str, Any]:
        devices = await asyncio.to_thread(hub.probe_all)
        return {"devices": [d.as_dict() for d in devices]}

    @app.post("/devices/remove")
    async def remove_device(body: DeviceRef,
                            identity=Depends(require("remove"))) -> dict[str, Any]:
        return {"id": body.id, "removed": registry.remove(body.id)}

    @app.post("/route")
    async def route(body: RouteRequest,
                    identity=Depends(require("route"))) -> dict[str, Any]:
        route_path = body.route if body.route.startswith("/") else "/" + body.route
        if not identity.may_call(route_path):
            raise HTTPException(
                403,
                f"{identity.name} ({identity.role}) may not call {route_path}: "
                f"it needs route plus {hubauth.HUB_ROUTE_CAPABILITY.get(route_path, 'a known route')}")
        try:
            return await asyncio.to_thread(hub.route, body.device, route_path,
                                           body.body, identity.name)
        except DeviceError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/identity")
    async def whoami(identity=Depends(require("route"))) -> dict[str, Any]:
        """What this token may do - useful when a 403 needs explaining."""
        return {"identity": identity.as_dict(),
                "routes": sorted(hubauth.HUB_ROUTE_CAPABILITY)}

    @app.get("/hub")
    async def hub_page() -> HTMLResponse:
        if page is None or not page.is_file():
            raise HTTPException(404, "hub.html is missing from this install")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    return app


def main() -> int:
    """``python -m folderhost.hub`` — the hub as its own process."""
    import sys

    used = load_env()
    try:
        identities = hubauth.HubIdentities.from_env(dict(os.environ))
    except hubauth.HubAuthError as exc:
        print(f"folderhost hub: {exc}", file=sys.stderr)
        print("  .env files read: " +
              (", ".join(str(p) for p in used) if used else "none found"),
              file=sys.stderr)
        print("  generate one with: python -c \"import secrets; "
              "print(secrets.token_urlsafe(32))\"", file=sys.stderr)
        return 2

    host = (os.environ.get("FOLDERHOST_HUB_HOST") or "127.0.0.1").strip()
    port = int(os.environ.get("FOLDERHOST_HUB_PORT") or 8788)
    devices = Path(os.environ.get("FOLDERHOST_HUB_DEVICES")
                   or Path(".folderhost") / "hub-devices.json")
    policy = hubnet.Policy.from_env(
        dict(os.environ),
        timeout=float(os.environ.get("FOLDERHOST_HUB_TIMEOUT") or 20),
        max_bytes=int(os.environ.get("FOLDERHOST_HUB_MAX_RESPONSE") or 10 * 1024 * 1024),
    )
    registry = Registry(devices, policy)
    invalid = [d.id for d in registry.all() if d.invalid]
    page = Path(__file__).parent / "assets" / "hub.html"
    app = create_hub_app(registry, identities, page, policy)

    import uvicorn
    print(f"folderhost hub {VERSION} - {len(registry)} device(s) - http://{host}:{port}")
    print(f"  registry: {devices}")
    print(f"  identities: {', '.join(identities.names)} (no tokens shown)")
    print(f"  https only: {not policy.allow_plaintext} | private: {policy.allow_private} "
          f"| loopback: {policy.allow_loopback}")
    if invalid:
        print(f"  {len(invalid)} device(s) fail the destination policy: {', '.join(invalid)}")
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":  # pragma: no cover - a process entry point
    raise SystemExit(main())
