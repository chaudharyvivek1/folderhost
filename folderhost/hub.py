"""A hub for several folderhost instances.

Each computer already runs its own instance behind its own tunnel. The hub is
the thing that makes them one address: it holds a registry of devices, forwards
a request to the one you named, and tells you which are reachable.

Deliberately small:

* **A JSON file, not a database.** The registry is a list of devices with a URL
  and a token each; SQLite would be more machinery than the data deserves, and
  Postgres would be a second service to keep alive.
* **Devices are dialled, not dialling.** The hub calls the device's tunnel URL.
  That needs no inbound port on the device beyond the tunnel it already has, and
  no long-lived connection to babysit. The cost is that a device which is down
  fails at request time instead of disappearing from a live socket.
* **The hub is a credential vault.** Every device token is stored here, so the
  hub's own token is the most valuable secret in the system. The file is written
  ``0600`` and the hub refuses to start without a token.

What it is not: a message queue, a scheduler, or a place to run anything. It
forwards and it reports.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

VERSION = "1.17.0"

#: How long a health answer is trusted before the device is asked again.
HEALTH_TTL = 5.0


class DeviceError(ValueError):
    pass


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

    def as_dict(self, reveal: bool = False) -> dict:
        data = {
            "id": self.id,
            "label": self.label or self.id,
            "url": self.url,
            "online": self.online,
            "version": self.version,
            "checked_at": self.checked_at,
            "error": self.error,
        }
        # A token is never in a response.  Even the hub's own owner reads it
        # from the file, not from an API call.
        if reveal:
            data["token"] = self.token
        return data


class Registry:
    """Devices on disk, plus their last health answer in memory."""

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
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
        return device

    def __len__(self) -> int:
        with self._lock:
            return len(self._devices)

    # ------------------------------------------------------------------ write
    def upsert(self, device_id: str, url: str, token: str, label: str = "") -> Device:
        device_id = (device_id or "").strip()
        url = (url or "").strip().rstrip("/")
        token = (token or "").strip()
        if not device_id or not url or not token:
            raise DeviceError("a device needs an id, a url and a token")
        if not url.startswith(("http://", "https://")):
            raise DeviceError("url must start with http:// or https://")
        with self._lock:
            existing = self._devices.get(device_id)
            device = Device(id=device_id, url=url, token=token,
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


class Hub:
    """Registry plus the two things you do with it: probe and forward."""

    def __init__(self, registry: Registry, token: str, timeout: float = 20.0) -> None:
        if not token:
            raise DeviceError("the hub needs a token (FOLDERHOST_HUB_TOKEN)")
        self.registry = registry
        self.token = token
        self.timeout = timeout
        #: How a request reaches a device.  A test swaps this.
        self.poster = self._post

    # ------------------------------------------------------------------ probe
    def probe(self, device: Device, force: bool = False) -> Device:
        now = time.time()
        if not force and device.checked_at and now - device.checked_at < HEALTH_TTL:
            return device
        try:
            with urllib.request.urlopen(device.url + "/healthz", timeout=3) as response:
                body = json.loads(response.read().decode("utf-8"))
            device.online = bool(body.get("ok"))
            device.error = ""
        except urllib.error.HTTPError as exc:
            device.online = False
            device.error = f"HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001 - a dead device is not a crash
            device.online = False
            device.error = type(exc).__name__
        device.checked_at = time.time()
        if device.online:
            device.version = self._version(device)
        return device

    def _version(self, device: Device) -> str:
        try:
            request = urllib.request.Request(
                device.url + "/info", data=b"{}", method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {device.token}"})
            with urllib.request.urlopen(request, timeout=3) as response:
                return str(json.loads(response.read().decode("utf-8")).get("version", ""))
        except Exception:  # noqa: BLE001
            return ""

    def probe_all(self, force: bool = False) -> list[Device]:
        devices = self.registry.all()
        threads = [threading.Thread(target=self.probe, args=(d, force), daemon=True)
                   for d in devices]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=6)
        return devices

    # ---------------------------------------------------------------- forward
    def route(self, device_id: str, route: str, body: dict) -> dict:
        device = self.registry.get(device_id)
        if not route.startswith("/"):
            route = "/" + route
        started = time.monotonic()
        status, payload = self.poster(device, route, body)
        return {
            "device": device.id,
            "route": route,
            "status": status,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "body": payload,
        }

    def _post(self, device: Device, route: str, body: dict) -> tuple[int, Any]:
        data = json.dumps(body or {}).encode("utf-8")
        request = urllib.request.Request(
            device.url + route, data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {device.token}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, _decode(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _decode(exc.read())
        except urllib.error.URLError as exc:
            raise DeviceError(f"{device.id} is unreachable: {exc.reason}") from exc

    # ------------------------------------------------------------------ token
    def accepts(self, presented: str | None) -> bool:
        import hmac
        if not presented:
            return False
        return hmac.compare_digest(self.token.encode("utf-8"),
                                   presented.encode("utf-8", "replace"))


def _decode(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return raw.decode("utf-8", "replace")[:2000]


# --------------------------------------------------------------------------- #
# the app
# --------------------------------------------------------------------------- #
class RegisterRequest(BaseModel):
    id: str = Field(..., description="A name you will use to address this device.")
    url: str = Field(..., description="The device's tunnel URL, no trailing slash.")
    token: str = Field(..., description="That device's token.")
    label: str = ""


class DeviceRef(BaseModel):
    id: str


class RouteRequest(BaseModel):
    device: str
    route: str
    body: dict = Field(default_factory=dict)


def create_hub_app(registry: Registry, token: str, page: Path | None = None) -> FastAPI:
    hub = Hub(registry, token)
    app = FastAPI(title="folderhost hub", version=VERSION, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.state.hub = hub

    def require_token(request: Request) -> None:
        presented = ""
        header = request.headers.get("authorization") or ""
        if header.lower().startswith("bearer "):
            presented = header[7:].strip()
        presented = presented or (request.headers.get("x-folderhost-token") or "").strip()
        if not hub.accepts(presented):
            raise HTTPException(401, "hub token required",
                                headers={"WWW-Authenticate": "Bearer"})

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "service": "folderhost-hub", "version": VERSION,
                "devices": len(registry)}

    @app.post("/devices")
    async def register(body: RegisterRequest,
                       _: None = Depends(require_token)) -> dict[str, Any]:
        try:
            device = registry.upsert(body.id, body.url, body.token, body.label)
        except DeviceError as exc:
            raise HTTPException(400, str(exc)) from exc
        hub.probe(device, force=True)
        return {"device": device.as_dict()}

    @app.post("/devices/list")
    async def list_devices(_: None = Depends(require_token)) -> dict[str, Any]:
        devices = hub.probe_all()
        return {"devices": [d.as_dict() for d in devices]}

    @app.post("/devices/remove")
    async def remove_device(body: DeviceRef,
                            _: None = Depends(require_token)) -> dict[str, Any]:
        return {"id": body.id, "removed": registry.remove(body.id)}

    @app.post("/route")
    async def route(body: RouteRequest,
                    _: None = Depends(require_token)) -> dict[str, Any]:
        try:
            return hub.route(body.device, body.route, body.body)
        except DeviceError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/hub")
    async def hub_page() -> HTMLResponse:
        if page is None or not page.is_file():
            raise HTTPException(404, "hub.html is missing from this install")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    return app


def main() -> int:
    """``python -m folderhost.hub`` — the hub as its own process."""
    import sys

    token = (os.environ.get("FOLDERHOST_HUB_TOKEN") or "").strip()
    if not token:
        print("folderhost hub: set FOLDERHOST_HUB_TOKEN first.\n"
              "  python -c \"import secrets; print(secrets.token_urlsafe(32))\"\n"
              "then put it in .env as FOLDERHOST_HUB_TOKEN=...", file=sys.stderr)
        return 2
    host = (os.environ.get("FOLDERHOST_HUB_HOST") or "127.0.0.1").strip()
    port = int(os.environ.get("FOLDERHOST_HUB_PORT") or 8788)
    devices = Path(os.environ.get("FOLDERHOST_HUB_DEVICES")
                   or Path(".folderhost") / "hub-devices.json")
    registry = Registry(devices)
    page = Path(__file__).parent / "assets" / "hub.html"
    app = create_hub_app(registry, token, page)

    import uvicorn
    print(f"folderhost hub {VERSION} - {len(registry)} device(s) - http://{host}:{port}")
    print(f"  registry: {devices}")
    print(f"  dashboard: http://{host}:{port}/hub")
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":  # pragma: no cover - a process entry point
    raise SystemExit(main())
