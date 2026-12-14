"""Phase 11: regression tests for the ten hub findings.

Each test names the finding it pins. Run with: pytest -q
"""

from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost import hub as hub_module
from folderhost.hubauth import HubIdentities
from folderhost.hub import Device, DeviceError, Hub, Registry, create_hub_app, load_env
from folderhost.hubnet import DestinationError, Policy, fetch, fetch_json, validate

ADMIN = "hub-admin-token-1234567890"
AGENT = "hub-agent-token-1234567890"


class DeviceServer(BaseHTTPRequestHandler):
    """A loopback device that answers whatever the test needs."""
    hits: list[str] = []
    body_size = 2

    def log_message(self, *args):  # noqa: D401 - silence the test output
        pass

    def _send(self, status: int, payload: bytes, headers: dict | None = None):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        DeviceServer.hits.append(("GET", self.path))
        if self.path == "/healthz":
            self._send(200, json.dumps({"ok": True}).encode())
        elif self.path == "/redirect":
            self._send(302, b"", {"Location": "/landed"})
        elif self.path == "/huge":
            self._send(200, b'{"x":"' + b"a" * DeviceServer.body_size + b'"}')
        else:
            self._send(200, b"{}")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        DeviceServer.hits.append(("POST", self.path))
        if self.path == "/slow":
            time.sleep(1.5)
            self._send(200, b'{"ok":true}')
        elif self.path == "/huge":
            self._send(200, b'{"x":"' + b"a" * DeviceServer.body_size + b'"}')
        else:
            self._send(200, b'{"ok":true}')


@pytest.fixture(scope="module")
def device():
    server = HTTPServer(("127.0.0.1", 0), DeviceServer)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}", port
    server.shutdown()


def policy_for(port: int, **kwargs) -> Policy:
    kwargs.setdefault("allow_plaintext", True)
    kwargs.setdefault("allow_loopback", True)
    kwargs.setdefault("allowed_ports", frozenset({port, 80, 443, 8080, 8443, 8787, 8788}))
    return Policy(**kwargs)


# --------------------------------------------------------------------------- #
# HUB-01 — plaintext
# --------------------------------------------------------------------------- #
def test_hub_01_https_is_required_by_default():
    with pytest.raises(DestinationError) as exc:
        validate("http://example.com", Policy(allow_private=True))
    assert "plain http is refused" in str(exc.value)


def test_hub_01_plaintext_can_be_opted_into():
    target = validate("http://example.com", Policy(allow_plaintext=True,
                                                   allowed_hosts=frozenset({"example.com"})))
    assert target.scheme == "http"


def test_hub_01_https_is_accepted():
    target = validate("https://example.com", Policy(allow_private=True,
                                                    allowed_hosts=frozenset({"example.com"})))
    assert target.scheme == "https" and target.port == 443


# --------------------------------------------------------------------------- #
# HUB-04 — destination policy
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("url", [
    "https://169.254.169.254/latest/meta-data/",
    "https://100.100.100.200/",
    "http://[fd00:ec2::254]/",
])
def test_hub_04_cloud_metadata_is_refused(url):
    with pytest.raises(DestinationError) as exc:
        validate(url, Policy(allow_plaintext=True, allow_private=True, allow_loopback=True))
    assert "metadata" in str(exc.value)


def test_hub_04_loopback_is_refused_by_default():
    with pytest.raises(DestinationError) as exc:
        validate("https://127.0.0.1", Policy(allow_private=True))
    assert "loopback" in str(exc.value)


def test_hub_04_private_ranges_are_refused_by_default():
    for url in ("https://10.0.0.5", "https://192.168.1.10", "https://172.16.0.1"):
        with pytest.raises(DestinationError) as exc:
            validate(url, Policy())
        assert "private" in str(exc.value)


def test_hub_04_private_can_be_authorised_one_host_at_a_time():
    target = validate("https://10.0.0.5",
                      Policy(allowed_hosts=frozenset({"10.0.0.5"})))
    assert target.addresses == ("10.0.0.5",)


def test_hub_04_an_allowlist_refuses_everything_else():
    with pytest.raises(DestinationError) as exc:
        validate("https://evil.example.com",
                 Policy(allowed_hosts=frozenset({"good.example.com"})))
    assert "ALLOWED_HOSTS" in str(exc.value)


@pytest.mark.parametrize("url,why", [
    ("https://user:pass@example.com", "credential"),
    ("https://example.com\\@evil.com", "backslash"),
    ("https://example.com /x", "space"),
    ("https://example.com\n", "whitespace"),
    ("file:///etc/passwd", "http and https"),
    ("gopher://example.com", "http and https"),
])
def test_hub_04_ambiguous_urls_are_refused(url, why):
    with pytest.raises(DestinationError) as exc:
        validate(url, Policy(allow_plaintext=True, allow_private=True))
    assert why in str(exc.value).lower()


def test_hub_04_an_unusual_port_is_refused():
    with pytest.raises(DestinationError) as exc:
        validate("https://example.com:22", Policy(allow_private=True))
    assert "port 22" in str(exc.value)


def test_hub_04_a_name_that_does_not_resolve_is_refused():
    with pytest.raises(DestinationError) as exc:
        validate("https://does-not-exist.invalid", Policy(allow_private=True))
    assert "resolve" in str(exc.value)


def test_hub_04_ipv6_loopback_is_refused():
    with pytest.raises(DestinationError) as exc:
        validate("https://[::1]", Policy(allow_private=True))
    assert "loopback" in str(exc.value)


def test_hub_04_a_persisted_device_is_revalidated_on_load(tmp_path):
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({"devices": [
        {"id": "old", "url": "http://169.254.169.254", "token": "tok", "added_at": 1.0},
    ]}), encoding="utf-8")
    registry = Registry(path, Policy())
    device = registry.all()[0]
    assert device.invalid and "metadata" in device.invalid
    with pytest.raises(DeviceError):
        registry.get("old")


def test_hub_04_a_device_that_fails_the_policy_cannot_be_registered(tmp_path):
    registry = Registry(tmp_path / "d.json", Policy())
    with pytest.raises(DeviceError):
        registry.upsert("meta", "https://169.254.169.254", "tok")


# --------------------------------------------------------------------------- #
# HUB-02 — redirects and credential forwarding
# --------------------------------------------------------------------------- #
def test_hub_02_a_redirect_is_not_followed(device):
    url, port = device
    DeviceServer.hits = []
    status, _body, _truncated = fetch(url + "/redirect", policy=policy_for(port),
                                      method="GET")
    assert status == 302
    assert ("GET", "/landed") not in DeviceServer.hits


def test_hub_02_the_token_is_not_sent_anywhere_else(device):
    """No redirect is followed, so a 302 cannot carry the header onward."""
    url, port = device
    DeviceServer.hits = []
    fetch_json(url + "/redirect", policy=policy_for(port), method="GET",
               headers={"Authorization": "Bearer device-secret"})
    assert [hit for hit in DeviceServer.hits if hit[1] == "/landed"] == []


# --------------------------------------------------------------------------- #
# HUB-03 — identities
# --------------------------------------------------------------------------- #
def test_hub_03_an_agent_token_cannot_administer(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    identities = HubIdentities([("admin", ADMIN, "admin"), ("agent", AGENT, "agent")])
    client = TestClient(create_hub_app(registry, identities, policy=policy_for(port)))

    assert client.post("/devices", json={"id": "x", "url": url, "token": "t"},
                       headers={"Authorization": f"Bearer {AGENT}"}).status_code == 403
    assert client.post("/devices/remove", json={"id": "x"},
                       headers={"Authorization": f"Bearer {AGENT}"}).status_code == 403
    assert client.post("/devices/list", json={},
                       headers={"Authorization": f"Bearer {AGENT}"}).status_code == 403


def test_hub_03_an_agent_cannot_reach_credential_routes(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    registry.upsert("pc", url, "tok")
    identities = HubIdentities([("admin", ADMIN, "admin"), ("agent", AGENT, "agent")])
    client = TestClient(create_hub_app(registry, identities, policy=policy_for(port)))
    client.app.state.hub.poster = lambda d, r, b: (200, {"ok": True})
    for route in ("/tokens", "/revoke", "/approvals", "/backup"):
        response = client.post("/route", json={"device": "pc", "route": route},
                               headers={"Authorization": f"Bearer {AGENT}"})
        assert response.status_code == 403, route


# --------------------------------------------------------------------------- #
# HUB-05 — the event loop is not blocked
# --------------------------------------------------------------------------- #
def test_hub_05_probing_runs_off_the_event_loop(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    registry.upsert("pc", url, "tok")
    client = TestClient(create_hub_app(registry, ADMIN, policy=policy_for(port)))

    where = {}
    original = Hub.probe_all

    def spy(self, force=False):
        where["thread"] = threading.current_thread().name
        return original(self, force)

    Hub.probe_all = spy
    try:
        client.post("/devices/list", json={}, headers={"Authorization": f"Bearer {ADMIN}"})
    finally:
        Hub.probe_all = original
    assert where["thread"] != threading.main_thread().name


# --------------------------------------------------------------------------- #
# HUB-06 — timeouts
# --------------------------------------------------------------------------- #
def test_hub_06_the_timeout_is_configurable_and_named(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    registry.upsert("pc", url, "tok")
    hub = Hub(registry, policy_for(port, timeout=0.2))
    with pytest.raises(DeviceError) as exc:
        hub.route("pc", "/slow", {}, "admin")
    assert "may still be running there" in str(exc.value)


# --------------------------------------------------------------------------- #
# HUB-07 — bounded responses
# --------------------------------------------------------------------------- #
def test_hub_07_a_huge_response_is_truncated(device):
    url, port = device
    DeviceServer.body_size = 4 * 1024 * 1024
    try:
        status, body, truncated = fetch_json(
            url + "/huge", policy=policy_for(port, max_bytes=1024))
        assert status == 200 and truncated is True
        assert isinstance(body, (dict, str))
    finally:
        DeviceServer.body_size = 2


# --------------------------------------------------------------------------- #
# HUB-08 — credential storage
# --------------------------------------------------------------------------- #
def test_hub_08_the_registry_is_owner_only_on_posix(tmp_path, device):
    url, port = device
    path = tmp_path / "d.json"
    Registry(path, policy_for(port)).upsert("pc", url, "tok-secret")
    if os.name != "nt":
        assert oct(path.stat().st_mode)[-3:] == "600"


@pytest.mark.skipif(os.name == "nt", reason="icacls is the Windows path")
def test_hub_08_no_acl_call_on_posix(tmp_path, device, monkeypatch):
    url, port = device
    called = []
    monkeypatch.setattr(hub_module.subprocess, "run",
                        lambda *a, **k: called.append(a) or None)
    Registry(tmp_path / "d.json", policy_for(port)).upsert("pc", url, "tok")
    assert called == []          # icacls is a Windows-only concern


# --------------------------------------------------------------------------- #
# HUB-09 — .env loading
# --------------------------------------------------------------------------- #
def test_hub_09_env_files_are_read_without_overriding_the_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("FOLDERHOST_HUB_TOKEN=from-file\nFOLDERHOST_HUB_PORT=9999\n",
                   encoding="utf-8")
    monkeypatch.delenv("FOLDERHOST_HUB_TOKEN", raising=False)
    monkeypatch.setenv("FOLDERHOST_HUB_PORT", "1111")
    used = load_env([env])
    assert used == [env]
    assert os.environ["FOLDERHOST_HUB_TOKEN"] == "from-file"
    assert os.environ["FOLDERHOST_HUB_PORT"] == "1111"      # the environment wins


def test_hub_09_a_missing_env_file_is_not_an_error(tmp_path):
    assert load_env([tmp_path / "nope.env"]) == []


# --------------------------------------------------------------------------- #
# HUB-10 — bounded probes
# --------------------------------------------------------------------------- #
def test_hub_10_probes_are_bounded(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    for n in range(60):
        registry.upsert(f"dev{n}", url, "tok")

    peak = {"threads": 0}
    original = Hub.probe

    def spy(self, device_, force=False):
        # Count this hub's own probe threads, not every thread in the process.
        peak["threads"] = max(peak["threads"], len(
            [t for t in threading.enumerate() if t.name.startswith("hub-probe")]))
        time.sleep(0.05)
        return device_

    Hub.probe = spy
    try:
        Hub(registry, policy_for(port)).probe_all(force=True)
    finally:
        Hub.probe = original
    assert peak["threads"] <= hub_module.MAX_PROBES
    assert peak["threads"] > 0


# --------------------------------------------------------------------------- #
# backpressure
# --------------------------------------------------------------------------- #
def test_a_per_identity_inflight_limit_pushes_back(tmp_path, device):
    url, port = device
    registry = Registry(tmp_path / "d.json", policy_for(port))
    registry.upsert("pc", url, "tok")
    hub = Hub(registry, policy_for(port))
    hub._inflight["admin"] = hub_module.MAX_INFLIGHT_PER_IDENTITY
    with pytest.raises(DeviceError) as exc:
        hub.route("pc", "/read", {}, "admin")
    assert "in flight" in str(exc.value)
