"""Tests for the approval gate: /approvals, /decide and the guarded routes.

Run with: pytest -q
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.approvals import ApprovalQueue, Denied
from folderhost.config import Config

TOKEN = "test-token-1234567890"
PY = f'"{sys.executable}"'


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    jail = tmp_path / "box"
    jail.mkdir()
    (jail / "hello.txt").write_text("hello world\n")
    return jail


# --------------------------------------------------------------------------- #
# the queue on its own
# --------------------------------------------------------------------------- #
def test_unguarded_route_passes_straight_through(root):
    queue = ApprovalQueue(routes=("spawn",))
    assert asyncio.run(queue.gate("read", "hello.txt", "1.2.3.4")) is None


def test_deny_pattern_refuses_without_waiting():
    queue = ApprovalQueue(routes=("spawn",), deny_cmds=(r"rm\s+-rf",))
    with pytest.raises(Denied, match="DENY_CMDS"):
        asyncio.run(queue.gate("spawn", "rm -rf /", "1.2.3.4", "rm -rf /"))


def test_allow_pattern_skips_the_wait():
    queue = ApprovalQueue(routes=("spawn",), allow_cmds=(r"^npm run dev",))
    decision = asyncio.run(queue.gate("spawn", "npm run dev", "1.2.3.4", "npm run dev"))
    assert decision["auto"] == "allow_cmds"
    assert queue.pending() == []


def test_click_releases_a_waiting_request():
    queue = ApprovalQueue(routes=("spawn",), timeout_s=5)

    async def scenario():
        task = asyncio.create_task(queue.gate("spawn", "npm run dev", "1.2.3.4", "npm run dev"))
        await asyncio.sleep(0.05)
        pending = queue.pending()
        assert len(pending) == 1
        assert pending[0]["route"] == "spawn"
        assert queue.decide(pending[0]["id"], True, "1.2.3.4") is True
        return await task

    decision = asyncio.run(scenario())
    assert decision["allow"] is True
    assert decision["auto"] == "click"
    assert queue.pending() == []


def test_click_deny_refuses():
    queue = ApprovalQueue(routes=("spawn",), timeout_s=5)

    async def scenario():
        task = asyncio.create_task(queue.gate("spawn", "x", "1.2.3.4", "x"))
        await asyncio.sleep(0.05)
        queue.decide(queue.pending()[0]["id"], False, "1.2.3.4")
        with pytest.raises(Denied, match="denied in the folderhost widget"):
            await task

    asyncio.run(scenario())


def test_timeout_follows_the_default():
    denied = ApprovalQueue(routes=("spawn",), timeout_s=1, default="deny")
    started = time.monotonic()
    with pytest.raises(Denied, match="nobody approved"):
        asyncio.run(denied.gate("spawn", "x", "1.2.3.4", "x"))
    assert time.monotonic() - started >= 0.9

    allowed = ApprovalQueue(routes=("spawn",), timeout_s=1, default="allow")
    decision = asyncio.run(allowed.gate("spawn", "x", "1.2.3.4", "x"))
    assert decision["auto"] == "timeout_allow"


def test_only_allowed_addresses_may_decide():
    queue = ApprovalQueue(routes=("spawn",), allowed_ips=("10.0.0.0/8",))
    assert queue.may_decide("10.1.2.3") is True
    assert queue.may_decide("203.0.113.9") is False

    async def scenario():
        task = asyncio.create_task(queue.gate("spawn", "x", "203.0.113.9", "x"))
        await asyncio.sleep(0.05)
        approval_id = queue.pending()[0]["id"]
        assert queue.decide(approval_id, True, "203.0.113.9") is False   # wrong IP
        assert queue.decide(approval_id, True, "10.1.2.3") is True      # right IP
        return await task

    assert asyncio.run(scenario())["allow"] is True


def test_rules_are_reported():
    queue = ApprovalQueue(routes=("spawn", "delete"), timeout_s=90, default="deny",
                          allow_cmds=("^git ",), deny_cmds=("rm -rf",),
                          allowed_ips=("10.0.0.0/8",))
    rules = queue.rules()
    assert rules["enabled"] is True
    assert rules["approve_routes"] == ["spawn", "delete"]
    assert rules["timeout_s"] == 90
    assert rules["default"] == "deny"
    assert rules["allow_cmds"] == ["^git "]
    assert rules["deny_cmds"] == ["rm -rf"]
    assert rules["allowed_ips"] == ["10.0.0.0/8"]


# --------------------------------------------------------------------------- #
# through the API
# --------------------------------------------------------------------------- #
def make(root: Path, **kwargs) -> TestClient:
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


def test_approvals_endpoint_shape(root):
    body = make(root).post("/approvals", json={}, headers=auth()).json()
    assert body["pending"] == []
    # "tool" joined in 1.14.0 (a mutating dev tool asks first) and "oauth" in
    # 1.19.0 (a PKCE consent is a human decision like any other).
    assert body["rules"]["approve_routes"] == ["spawn", "delete", "tool", "oauth"]
    assert body["rules"]["default"] == "deny"


def test_rules_say_whether_the_gate_is_on(root):
    """A disabled gate must be visible: otherwise an idle server and a switched-off
    one look identical in the widget."""
    on = make(root).post("/approvals", json={}, headers=auth()).json()
    assert on["rules"]["enabled"] is True          # the default, since 1.8.0
    off = make(root, approvals=False).post("/approvals", json={},
                                           headers=auth()).json()
    assert off["rules"]["enabled"] is False


def test_approvals_requires_the_token(root):
    assert make(root).post("/approvals", json={}).status_code == 401
    assert make(root).post("/decide", json={"id": "x", "allow": True}).status_code == 401


def test_decide_refuses_an_address_that_is_not_allowed(root):
    client = make(root, approval_ips=("10.0.0.0/8",))
    response = client.post("/decide", json={"id": "deadbeef", "allow": True},
                           headers=auth())
    assert response.status_code == 403
    assert "may not approve" in response.json()["detail"]


def test_decide_on_an_unknown_id_is_not_applied(root):
    body = make(root).post("/decide", json={"id": "deadbeef", "allow": True},
                           headers=auth()).json()
    assert body == {"id": "deadbeef", "allow": True, "applied": False}


def test_spawn_waits_then_refuses_when_nobody_clicks(root):
    client = make(root, allow_spawn=True, approvals=True,
                  approve_routes=("spawn",), approval_timeout=1,
                  approval_default="deny")
    started = time.monotonic()
    response = client.post("/spawn", json={"cmd": f'{PY} -c "print(1)"'},
                           headers=auth())
    assert response.status_code == 403
    assert "nobody approved" in response.json()["detail"]
    assert time.monotonic() - started >= 0.9


def test_allow_cmds_lets_a_spawn_through(root):
    client = make(root, allow_spawn=True, approvals=True,
                  approve_routes=("spawn",), approval_timeout=1,
                  approve_cmds=(r"python",))
    response = client.post("/spawn", json={"cmd": f'{PY} -c "print(1)"'},
                           headers=auth())
    assert response.status_code == 200, response.text
    client.post("/kill", json={"id": response.json()["id"], "force": True},
                headers=auth())


def test_deny_cmds_blocks_a_spawn(root):
    client = make(root, allow_spawn=True, approvals=True,
                  approve_routes=("spawn",), deny_cmds=(r"curl",))
    response = client.post("/spawn", json={"cmd": "curl http://example.com"},
                           headers=auth())
    assert response.status_code == 403
    assert "DENY_CMDS" in response.json()["detail"]


def test_delete_waits_for_approval(root):
    client = make(root, approvals=True, approve_routes=("delete",),
                  approval_timeout=1, approval_default="deny")
    response = client.post("/delete", json={"path": "hello.txt"}, headers=auth())
    assert response.status_code == 403
    assert (root / "hello.txt").exists()


def test_exec_is_not_gated_by_default(root):
    client = make(root, approvals=True)
    response = client.post("/exec", json={"cmd": f'{PY} -c "print(2)"'},
                           headers=auth())
    assert response.status_code == 200


def test_approvals_can_be_switched_off(root):
    client = make(root, allow_spawn=True, approvals=False)
    response = client.post("/spawn", json={"cmd": f'{PY} -c "print(1)"'},
                           headers=auth())
    assert response.status_code == 200
    client.post("/kill", json={"id": response.json()["id"], "force": True},
                headers=auth())


def test_widget_is_served_without_a_token(root):
    response = make(root).get("/ui")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "folderhost" in response.text.lower()


def test_widget_can_be_switched_off(root):
    assert make(root, ui=False).get("/ui").status_code == 404


def test_widget_gets_a_csp_that_allows_its_own_inline_code(root):
    """The page is one file with inline CSS and JS; every other route is strict."""
    client = make(root)
    ui = client.get("/ui")
    csp = ui.headers["content-security-policy"]
    assert "script-src 'unsafe-inline'" in csp
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp

    api = client.post("/approvals", json={}, headers=auth())
    assert "unsafe-inline" not in api.headers["content-security-policy"]
    assert api.headers["content-security-policy"].startswith("default-src 'none'")


def test_a_browser_landing_on_root_is_sent_to_the_widget(root):
    client = make(root)
    page = client.get("/", headers={"accept": "text/html,application/xhtml+xml"},
                      follow_redirects=False)
    assert page.status_code == 302
    assert page.headers["location"] == "/ui"
    api = client.get("/", headers={"accept": "application/json"})
    assert api.status_code == 200
    assert api.json()["service"] == "folderhost"


def test_approvals_are_on_by_default(root):
    """A fresh install must gate the risky routes, not rely on the operator."""
    assert Config(root=root, token=TOKEN).approvals is True


def test_a_request_cannot_approve_itself(root):
    """The point of the gate is that somebody else looks at it."""
    client = make(root, allow_spawn=True, approvals=True, approve_routes=("spawn",),
                  approval_timeout=5,
                  named_tokens=("alice:tok-alice-123456:owner",
                                "bob:tok-bob-123456:owner"))
    import threading, time as _t
    threading.Thread(
        target=lambda: client.post("/spawn", json={"cmd": "echo hi"},
                                   headers={"Authorization": "Bearer tok-alice-123456"}),
        daemon=True).start()
    for _ in range(40):
        _t.sleep(0.05)
        pending = client.post("/approvals", json={},
                              headers={"Authorization": "Bearer tok-alice-123456"}).json()["pending"]
        if pending:
            break
    assert pending, "the request never reached the queue"
    mine = client.post("/decide", json={"id": pending[0]["id"], "allow": True},
                       headers={"Authorization": "Bearer tok-alice-123456"})
    assert mine.status_code == 403
    assert "cannot approve its own request" in mine.json()["detail"]
    other = client.post("/decide", json={"id": pending[0]["id"], "allow": False},
                        headers={"Authorization": "Bearer tok-bob-123456"})
    assert other.status_code == 200
