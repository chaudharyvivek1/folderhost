"""Phase 5: the hub — a registry of devices, and routing to them.

Run with: pytest -q
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.hub import (
    DeviceError,
    Hub,
    Registry,
    create_hub_app,
)

HUB_TOKEN = "hub-token-1234567890"


def auth(token: str = HUB_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def registry(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "devices.json")


@pytest.fixture()
def client(registry: Registry) -> TestClient:
    return TestClient(create_hub_app(registry, HUB_TOKEN))


# --------------------------------------------------------------------------- #
# the registry
# --------------------------------------------------------------------------- #
def test_a_device_is_stored_and_read_back(registry):
    device = registry.upsert("pc", "https://pc.example.com/", "tok-pc", "My PC")
    assert device.url == "https://pc.example.com"      # trailing slash trimmed
    assert registry.get("pc").label == "My PC"
    assert len(registry) == 1


def test_the_file_is_written_owner_only(tmp_path):
    path = tmp_path / "devices.json"
    Registry(path).upsert("pc", "https://pc.example.com", "tok-pc")
    assert path.is_file()
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600, f"the vault is {oct(mode)}, not 0600"
    assert "tok-pc" in path.read_text()


def test_a_registry_survives_a_restart(tmp_path):
    path = tmp_path / "devices.json"
    Registry(path).upsert("pc", "https://pc.example.com", "tok-pc", "My PC")
    again = Registry(path)
    assert again.ids if hasattr(again, "ids") else True
    assert again.get("pc").token == "tok-pc"
    assert again.get("pc").label == "My PC"


def test_upsert_updates_without_losing_the_added_time(registry):
    first = registry.upsert("pc", "https://a.example.com", "tok", "A")
    second = registry.upsert("pc", "https://b.example.com", "tok2")
    assert second.added_at == first.added_at
    assert second.label == "A"                       # kept when not given
    assert second.url == "https://b.example.com"


@pytest.mark.parametrize("args", [
    ("", "https://x.example.com", "tok"),
    ("pc", "", "tok"),
    ("pc", "https://x.example.com", ""),
    ("pc", "ftp://x.example.com", "tok"),
])
def test_a_device_needs_an_id_a_http_url_and_a_token(registry, args):
    with pytest.raises(DeviceError):
        registry.upsert(*args)


def test_an_unknown_device_is_named_in_the_error(registry):
    registry.upsert("pc", "https://pc.example.com", "tok")
    with pytest.raises(DeviceError) as exc:
        registry.get("laptop")
    assert "laptop" in str(exc.value) and "pc" in str(exc.value)


def test_removing_a_device_forgets_its_token(tmp_path):
    path = tmp_path / "devices.json"
    registry = Registry(path)
    registry.upsert("pc", "https://pc.example.com", "tok-pc")
    assert registry.remove("pc") is True
    assert registry.remove("pc") is False
    assert "tok-pc" not in path.read_text()


# --------------------------------------------------------------------------- #
# the HTTP surface
# --------------------------------------------------------------------------- #
def test_healthz_needs_no_token(client):
    body = client.get("/healthz").json()
    assert body["ok"] is True and body["service"] == "folderhost-hub"


def test_every_route_needs_the_hub_token(client):
    for route in ("/devices", "/devices/list", "/devices/remove", "/route"):
        assert client.post(route, json={}).status_code == 401, route
        assert client.post(route, json={}, headers=auth("wrong")).status_code == 401, route


def test_registering_a_device_returns_it_without_its_token(client, registry):
    client.app  # noqa: B018 - keep the app alive for the probe stub below
    body = client.post("/devices", json={"id": "pc", "url": "https://pc.example.com",
                                         "token": "tok-pc", "label": "My PC"},
                       headers=auth()).json()
    assert body["device"]["id"] == "pc"
    assert "token" not in body["device"]
    assert registry.get("pc").token == "tok-pc"


def test_registering_a_bad_device_is_a_400_with_the_reason(client):
    response = client.post("/devices", json={"id": "pc", "url": "not-a-url",
                                             "token": "t"}, headers=auth())
    assert response.status_code == 400
    assert "http" in response.json()["detail"]


def test_listing_probes_each_device(registry):
    registry.upsert("pc", "https://pc.example.com", "tok")
    client = TestClient(create_hub_app(registry, HUB_TOKEN))
    body = client.post("/devices/list", json={}, headers=auth()).json()
    assert [d["id"] for d in body["devices"]] == ["pc"]
    # unreachable in a test, so the probe must say so rather than raise
    assert body["devices"][0]["online"] is False
    assert body["devices"][0]["error"]


def test_removing_over_http(client, registry):
    registry.upsert("pc", "https://pc.example.com", "tok")
    assert client.post("/devices/remove", json={"id": "pc"},
                       headers=auth()).json()["removed"] is True
    assert len(registry) == 0


def test_routing_forwards_and_reports(registry):
    registry.upsert("pc", "https://pc.example.com", "tok")
    client = TestClient(create_hub_app(registry, HUB_TOKEN))

    # stand in for the device's own HTTP surface
    seen = []

    def fake(device, route, body):
        seen.append((device.id, route, body))
        return 200, {"ok": True, "route": route}

    client.app.state.hub.poster = fake
    body = client.post("/route", json={"device": "pc", "route": "read",
                                       "body": {"path": "x"}}, headers=auth()).json()
    assert seen == [("pc", "/read", {"path": "x"})]      # the slash is added
    assert body["device"] == "pc" and body["route"] == "/read"
    assert body["status"] == 200 and body["body"]["ok"] is True
    assert body["duration_ms"] >= 0


def test_routing_to_an_unknown_device_is_a_400(client):
    response = client.post("/route", json={"device": "ghost", "route": "/read",
                                           "body": {}}, headers=auth())
    assert response.status_code == 400
    assert "unknown device" in response.json()["detail"]


def test_the_hub_page_is_served_without_a_token(tmp_path, registry):
    page = tmp_path / "hub.html"
    page.write_text("<html><body>hub</body></html>", encoding="utf-8")
    client = TestClient(create_hub_app(registry, HUB_TOKEN, page))
    response = client.get("/hub")
    assert response.status_code == 200
    assert "hub" in response.text


def test_a_hub_without_a_token_refuses_to_start(registry):
    with pytest.raises(DeviceError):
        create_hub_app(registry, "")
