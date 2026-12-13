"""Tests for the security hardening pass.

Covers the four changes made after the 2026-12-13 audit of a live install:

* baseline security headers on every response
* the unauthenticated ``/`` no longer fingerprints the build
* an optional IP allowlist
* the ``.folderhost`` state folder is never served by the file API
* the Windows environment passthrough that Winsock needs

Run with: pytest -q
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.executor import build_env
from folderhost.security import ip_allowed, is_protected

TOKEN = "test-token-1234567890"


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    jail = tmp_path / "box"
    jail.mkdir()
    (jail / "hello.txt").write_text("hello world\n")
    (jail / ".folderhost").mkdir()
    (jail / ".folderhost" / "audit.log").write_text('{"action": "exec"}\n')
    (jail / ".folderhost" / "handover.txt").write_text("TOKEN=secret\n")
    return jail


def make(root: Path, **kwargs) -> TestClient:
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# fingerprinting
# --------------------------------------------------------------------------- #
def test_index_does_not_leak_version(root):
    body = make(root).get("/").json()
    assert body["service"] == "folderhost"
    assert "version" not in body


def test_healthz_stays_public_and_minimal(root):
    body = make(root).get("/healthz").json()
    assert body == {"ok": True, "service": "folderhost"}


# --------------------------------------------------------------------------- #
# security headers
# --------------------------------------------------------------------------- #
def test_security_headers_on_every_response(root):
    client = make(root)
    for response in (client.get("/healthz"), client.get("/"),
                     client.post("/exec", json={"cmd": "echo x"})):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        # No https in the test client, so no HSTS.
        assert "strict-transport-security" not in response.headers


def test_hsts_appears_behind_a_https_proxy(root):
    response = make(root).get("/healthz", headers={"x-forwarded-proto": "https"})
    assert response.headers["strict-transport-security"] == "max-age=31536000"


def test_security_headers_can_be_disabled(root):
    response = make(root, security_headers=False).get("/healthz")
    assert "x-frame-options" not in response.headers


# --------------------------------------------------------------------------- #
# IP allowlist
# --------------------------------------------------------------------------- #
def test_ip_allowed_helper():
    assert ip_allowed((), "203.0.113.9") is True
    assert ip_allowed(("203.0.113.0/24",), "203.0.113.9") is True
    assert ip_allowed(("203.0.113.0/24",), "198.51.100.9") is False
    assert ip_allowed(("203.0.113.9",), "203.0.113.9") is True
    assert ip_allowed(("::1",), "::1") is True
    assert ip_allowed(("not-an-ip",), "203.0.113.9") is False
    assert ip_allowed(("10.0.0.0/8",), "unknown") is False


def test_allowlist_blocks_other_addresses(root):
    client = make(root, allow_ips=("10.0.0.0/8",))
    response = client.post("/exec", json={"cmd": "echo x"}, headers=auth())
    assert response.status_code == 403
    assert "not allowed" in response.json()["detail"]


def test_allowlist_permits_an_address_behind_the_tunnel(root):
    client = make(root, allow_ips=("203.0.113.0/24",), trust_proxy=True)
    allowed = client.post("/read", json={"path": "hello.txt"},
                          headers={**auth(), "CF-Connecting-IP": "203.0.113.7"})
    assert allowed.status_code == 200
    denied = client.post("/read", json={"path": "hello.txt"},
                         headers={**auth(), "CF-Connecting-IP": "198.51.100.7"})
    assert denied.status_code == 403


# --------------------------------------------------------------------------- #
# state folder
# --------------------------------------------------------------------------- #
def test_state_folder_is_not_readable(root):
    client = make(root)
    for name in ("audit.log", "handover.txt"):
        response = client.post("/read", json={"path": f".folderhost/{name}"},
                               headers=auth())
        assert response.status_code == 403
        assert ".folderhost" in response.json()["detail"]


def test_state_folder_is_not_listable_or_writable(root):
    client = make(root)
    assert client.post("/list", json={"path": ".folderhost"},
                       headers=auth()).status_code == 403
    assert client.post("/write", json={"path": ".folderhost/x", "content": "y"},
                       headers=auth()).status_code == 403


def test_state_folder_is_hidden_from_parent_listing_and_search(root):
    client = make(root)
    listing = client.post("/list", json={"path": "."}, headers=auth()).json()
    assert ".folderhost" not in [e["name"] for e in listing["entries"]]

    found = client.post("/search", json={"pattern": "TOKEN", "path": "."},
                        headers=auth()).json()
    assert all(".folderhost" not in hit["path"] for hit in found["hits"])


def test_is_protected_only_matches_state_folder(root):
    assert is_protected(root, root / ".folderhost" / "audit.log") is True
    assert is_protected(root, root / "hello.txt") is False
    assert is_protected(root, root) is False


# --------------------------------------------------------------------------- #
# Windows environment passthrough
# --------------------------------------------------------------------------- #
def test_windows_vars_are_passed_through_but_home_stays_jailed(root, monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT")
    monkeypatch.setenv("HOME", "/home/someone")
    env = build_env(root)
    assert env["SystemRoot"] == r"C:\Windows"
    assert env["PATHEXT"] == ".COM;.EXE;.BAT"
    assert env["HOME"] == str(root)          # still overridden by the jail
    assert env["FOLDERHOST"] == "1"


def test_unknown_env_vars_are_still_dropped(root, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "leak-me")
    assert "AWS_SECRET_ACCESS_KEY" not in build_env(root)
