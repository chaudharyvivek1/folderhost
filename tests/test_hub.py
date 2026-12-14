"""Phase 5 and 11: the hub — registry, routing, identities, destination policy.

Run with: pytest -q
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.hubauth import HubAuthError, HubIdentities
from folderhost.hub import Device, DeviceError, Hub, Registry, create_hub_app
from folderhost.hubnet import Policy

ADMIN = "hub-admin-token-1234567890"
AGENT = "hub-agent-token-1234567890"


def local_policy(port: int = 80, **kwargs) -> Policy:
    """A policy that allows the test device: loopback, plain http, its port."""
    ports = kwargs.pop("allowed_ports",
                        frozenset({80, 443, 8080, 8443, 8787, 8788, port}))
    return Policy(allow_plaintext=True, allow_loopback=True, allow_private=True,
                  allowed_ports=ports, **kwargs)


@pytest.fixture()
def policy() -> Policy:
    return local_policy()


@pytest.fixture()
def registry(tmp_path: Path, policy: Policy) -> Registry:
    return Registry(tmp_path / "devices.json", policy)


@pytest.fixture()
def identities() -> HubIdentities:
    return HubIdentities([("admin", ADMIN, "admin"), ("agent", AGENT, "agent")])


@pytest.fixture()
def client(registry: Registry, policy: Policy,
           identities: HubIdentities) -> TestClient:
    return TestClient(create_hub_app(registry, identities, policy=policy))


def auth(token: str = ADMIN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------------- #
# the registry
# --------------------------------------------------------------------------- #
def test_a_device_is_stored_and_read_back(registry):
    device = registry.upsert("pc", "http://127.0.0.1:80/", "tok-pc", "My PC")
    assert device.url == "http://127.0.0.1"          # trailing slash trimmed
    assert registry.get("pc").label == "My PC"
    assert len(registry) == 1


def test_the_file_is_written_owner_only(tmp_path, policy):
    path = tmp_path / "devices.json"
    Registry(path, policy).upsert("pc", "http://127.0.0.1:80", "tok-pc")
    assert path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "tok-pc" in path.read_text()


def test_a_registry_survives_a_restart(tmp_path, policy):
    path = tmp_path / "devices.json"
    Registry(path, policy).upsert("pc", "http://127.0.0.1:80", "tok-pc", "My PC")
    again = Registry(path, policy)
    assert again.get("pc").token == "tok-pc"
    assert again.get("pc").label == "My PC"


def test_upsert_updates_without_losing_the_added_time(registry):
    first = registry.upsert("pc", "http://127.0.0.1:80", "tok", "A")
    second = registry.upsert("pc", "http://127.0.0.1:8080", "tok2")
    assert second.added_at == first.added_at
    assert second.label == "A"
    assert second.url == "http://127.0.0.1:8080"


@pytest.mark.parametrize("args", [
    ("", "http://127.0.0.1:80", "tok"),
    ("pc", "", "tok"),
    ("pc", "http://127.0.0.1:80", ""),
    ("pc", "ftp://127.0.0.1", "tok"),
])
def test_a_device_needs_an_id_an_http_url_and_a_token(registry, args):
    with pytest.raises(DeviceError):
        registry.upsert(*args)


def test_an_unknown_device_is_named_in_the_error(registry):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    with pytest.raises(DeviceError) as exc:
        registry.get("laptop")
    assert "laptop" in str(exc.value) and "pc" in str(exc.value)


def test_removing_a_device_forgets_its_token(tmp_path, policy):
    path = tmp_path / "devices.json"
    registry = Registry(path, policy)
    registry.upsert("pc", "http://127.0.0.1:80", "tok-pc")
    assert registry.remove("pc") is True
    assert registry.remove("pc") is False
    assert "tok-pc" not in path.read_text()


# --------------------------------------------------------------------------- #
# identities
# --------------------------------------------------------------------------- #
def test_the_agent_token_is_separate_and_weaker():
    identities = HubIdentities([("admin", ADMIN, "admin"), ("agent", AGENT, "agent")])
    admin = identities.resolve(ADMIN)
    agent = identities.resolve(AGENT)
    assert admin.can("register") and admin.can("remove")
    assert not agent.can("register") and not agent.can("remove")
    assert agent.may_call("/read") and agent.may_call("/exec")
    assert not agent.may_call("/tokens")            # credential administration


def test_an_agent_token_equal_to_the_admin_one_is_refused():
    with pytest.raises(HubAuthError):
        HubIdentities.from_env({"FOLDERHOST_HUB_TOKEN": "same",
                                "FOLDERHOST_HUB_AGENT_TOKEN": "same"})


def test_an_unknown_role_is_refused():
    with pytest.raises(HubAuthError):
        HubIdentities([("x", "tok", "superuser")])


def test_a_hub_without_a_token_refuses_to_start(registry):
    with pytest.raises(HubAuthError):
        HubIdentities.from_env({})


def test_an_unknown_route_is_not_forwardable():
    agent = HubIdentities([("agent", AGENT, "agent")]).resolve(AGENT)
    assert not agent.may_call("/nonexistent")


# --------------------------------------------------------------------------- #
# the HTTP surface
# --------------------------------------------------------------------------- #
def test_healthz_needs_no_token(client):
    body = client.get("/healthz").json()
    assert body["ok"] is True and body["service"] == "folderhost-hub"


def test_every_route_needs_a_token(client):
    for route in ("/devices", "/devices/list", "/devices/remove", "/route"):
        assert client.post(route, json={}).status_code == 401, route
        assert client.post(route, json={}, headers=auth("wrong")).status_code == 401


def test_registering_a_device_returns_it_without_its_token(client, registry):
    body = client.post("/devices", json={"id": "pc", "url": "http://127.0.0.1:80",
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


def test_an_agent_cannot_register_a_device(client):
    response = client.post("/devices", json={"id": "pc", "url": "http://127.0.0.1:80",
                                             "token": "t"}, headers=auth(AGENT))
    assert response.status_code == 403
    assert "cannot register" in response.json()["detail"]


def test_an_agent_cannot_remove_a_device(client, registry):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    response = client.post("/devices/remove", json={"id": "pc"}, headers=auth(AGENT))
    assert response.status_code == 403
    assert len(registry) == 1


def test_listing_probes_each_device(registry, policy):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    client = TestClient(create_hub_app(registry, ADMIN, policy=policy))
    body = client.post("/devices/list", json={}, headers=auth()).json()
    assert [d["id"] for d in body["devices"]] == ["pc"]
    assert body["devices"][0]["online"] is False       # nothing listening
    assert body["devices"][0]["error"]


def test_removing_over_http(client, registry):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    assert client.post("/devices/remove", json={"id": "pc"},
                       headers=auth()).json()["removed"] is True
    assert len(registry) == 0


def test_routing_forwards_and_reports(registry, policy):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    client = TestClient(create_hub_app(registry, ADMIN, policy=policy))
    seen = []

    def fake(device, route, body):
        seen.append((device.id, route, body))
        return 200, {"ok": True, "route": route}

    client.app.state.hub.poster = fake
    body = client.post("/route", json={"device": "pc", "route": "read",
                                       "body": {"path": "x"}}, headers=auth()).json()
    assert seen == [("pc", "/read", {"path": "x"})]
    assert body["device"] == "pc" and body["route"] == "/read"
    assert body["status"] == 200 and body["body"]["ok"] is True


def test_routing_to_an_unknown_device_is_a_400(client):
    response = client.post("/route", json={"device": "ghost", "route": "/read",
                                           "body": {}}, headers=auth())
    assert response.status_code == 400
    assert "unknown device" in response.json()["detail"]


def test_an_agent_can_route_but_not_administer(client, registry):
    registry.upsert("pc", "http://127.0.0.1:80", "tok")
    client.app.state.hub.poster = lambda d, r, b: (200, {"ok": True})
    assert client.post("/route", json={"device": "pc", "route": "/read"},
                       headers=auth(AGENT)).status_code == 200
    refused = client.post("/route", json={"device": "pc", "route": "/tokens"},
                          headers=auth(AGENT))
    assert refused.status_code == 403
    assert "admin" in refused.json()["detail"]


def test_identity_explains_a_refusal(client):
    body = client.post("/identity", json={}, headers=auth(AGENT)).json()
    assert body["identity"]["role"] == "agent"
    assert "register" not in body["identity"]["capabilities"]


def test_the_hub_page_is_served_without_a_token(tmp_path, registry, policy):
    page = tmp_path / "hub.html"
    page.write_text("<html><body>hub</body></html>", encoding="utf-8")
    client = TestClient(create_hub_app(registry, ADMIN, page, policy))
    response = client.get("/hub")
    assert response.status_code == 200 and "hub" in response.text
