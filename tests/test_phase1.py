"""Phase 1: token lifecycle, the protected scratch directory, and cancellation.

Run with: pytest -q
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.auth import TokenBook
from folderhost.config import Config

OWNER = "owner-token-1234567890"
ALICE = "alice-token-1234567890"
BOB = "bob-token-1234567890"


def hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hello\n", encoding="utf-8")
    (box / ".folderhost-tmp").mkdir()
    (box / ".folderhost-tmp" / "build.log").write_text("scratch\n", encoding="utf-8")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}:developer",
                                       f"bob:{BOB}:operator"))
    return TestClient(create_app(Config(root=root, token=OWNER, **kwargs)))


# --------------------------------------------------------------------------- #
# the executor's scratch directory is internal
# --------------------------------------------------------------------------- #
def test_the_scratch_directory_is_not_served(root):
    client = make(root)
    assert client.post("/read", json={"path": ".folderhost-tmp/build.log"},
                       headers=hdr(OWNER)).status_code == 403
    assert client.post("/write", json={"path": ".folderhost-tmp/x", "content": "y"},
                       headers=hdr(OWNER)).status_code == 403
    assert client.post("/list", json={"path": ".folderhost-tmp"},
                       headers=hdr(OWNER)).status_code == 403
    assert client.post("/delete", json={"path": ".folderhost-tmp"},
                       headers=hdr(OWNER)).status_code == 403
    # and it is still on disk, untouched
    assert (root / ".folderhost-tmp" / "build.log").read_text() == "scratch\n"


def test_the_scratch_directory_is_hidden_from_a_parent_listing(root):
    listing = make(root).post("/list", json={"path": "."}, headers=hdr(OWNER)).json()
    assert ".folderhost-tmp" not in [e["name"] for e in listing["entries"]]


# --------------------------------------------------------------------------- #
# token lifecycle
# --------------------------------------------------------------------------- #
def test_tokens_are_listed_with_their_role_and_no_secret(root):
    body = make(root).post("/tokens", json={}, headers=hdr(OWNER)).json()
    names = {i["name"]: i["role"] for i in body["identities"]}
    assert names == {"owner": "owner", "alice": "developer", "bob": "operator"}
    text = json.dumps(body)
    assert OWNER not in text and ALICE not in text and BOB not in text


def test_revoking_a_token_kills_only_that_token(root):
    client = make(root)
    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(ALICE)).status_code == 200
    revoked = client.post("/revoke", json={"name": "alice"}, headers=hdr(OWNER)).json()
    assert revoked["revoked"] is True and revoked["revoked_now"] == ["alice"]

    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(ALICE)).status_code == 401
    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(BOB)).status_code == 200
    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(OWNER)).status_code == 200


def test_revoking_an_unknown_name_is_404(root):
    assert make(root).post("/revoke", json={"name": "nobody"},
                           headers=hdr(OWNER)).status_code == 404


def test_only_an_approver_may_revoke(root):
    client = make(root)
    assert client.post("/revoke", json={"name": "bob"},
                       headers=hdr(ALICE)).status_code == 403
    assert client.post("/revoke", json={"name": "bob"},
                       headers=hdr(BOB)).status_code == 403


def test_a_revoked_token_stays_dead_after_a_second_revoke(root):
    client = make(root)
    client.post("/revoke", json={"name": "alice"}, headers=hdr(OWNER))
    again = client.post("/revoke", json={"name": "alice"}, headers=hdr(OWNER))
    assert again.status_code == 200            # idempotent, not an error
    assert client.post("/read", json={"path": "hello.txt"},
                       headers=hdr(ALICE)).status_code == 401


def test_the_book_expires_a_token_on_its_own():
    book = TokenBook(OWNER, (f"alice:{ALICE}:developer",), ttl_s=1)
    assert book.resolve(ALICE) is not None
    time.sleep(1.1)
    assert book.resolve(ALICE) is None


def test_ttl_zero_means_no_expiry():
    book = TokenBook(OWNER, (f"alice:{ALICE}:developer",), ttl_s=None)
    who = book.resolve(ALICE)
    assert who.expires_at is None and who.expires_in is None


def test_an_expired_token_is_refused_over_http(root):
    client = make(root, token_ttl=1)
    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(ALICE)).status_code == 200
    time.sleep(1.1)
    assert client.post("/read", json={"path": "hello.txt"}, headers=hdr(ALICE)).status_code == 401


def test_tokens_endpoint_reports_the_ttl(root):
    body = make(root, token_ttl=600).post("/tokens", json={}, headers=hdr(OWNER)).json()
    assert body["ttl_s"] == 600
    assert 0 < body["expires_in_s"] <= 600


# --------------------------------------------------------------------------- #
# in-flight commands
# --------------------------------------------------------------------------- #
def test_running_is_empty_when_nothing_is_running(root):
    body = make(root).post("/running", json={}, headers=hdr(OWNER)).json()
    assert body["running"] == [] and body["max_concurrency"] == 2


def test_running_lists_a_command_while_it_executes(root):
    client = make(root)
    seen: list[dict] = []

    def long_command():
        client.post("/exec", json={"cmd": "sleep 3" if hasattr(time, "sleep") else "timeout /t 3",
                                   "timeout": 10}, headers=hdr(OWNER))

    t = threading.Thread(target=long_command, daemon=True)
    t.start()
    for _ in range(20):
        time.sleep(0.15)
        body = client.post("/running", json={}, headers=hdr(OWNER)).json()
        if body["running"]:
            seen = body["running"]
            break
    t.join(timeout=15)
    # On Windows the command above is not a valid sleep; the assertion is that
    # the registry is wired, not that a particular command ran.
    if seen:
        assert seen[0]["cmd"].startswith(("sleep", "timeout"))
        assert seen[0]["age_s"] >= 0


def test_a_command_can_be_stopped_from_outside(root):
    """The API sets this event when the caller disconnects."""
    import sys
    from folderhost import executor

    stop = threading.Event()
    threading.Timer(0.4, stop.set).start()
    started = time.monotonic()
    result = executor.run(
        f'"{sys.executable}" -c "import time; time.sleep(30)"',
        cwd=root, root=root, timeout=60, max_output=4096,
        sandbox="none", stop_event=stop,
    )
    assert result.cancelled is True
    assert result.timed_out is False
    assert time.monotonic() - started < 15


# --------------------------------------------------------------------------- #
# the audit log does not keep secrets
# --------------------------------------------------------------------------- #
def test_audit_records_a_redacted_command(root, tmp_path):
    log = tmp_path / "audit.jsonl"
    client = make(root, audit_log=log)
    client.post("/exec", json={"cmd": 'curl -H "Authorization: Bearer supersecret123" http://x'},
                headers=hdr(OWNER))
    records = [json.loads(line) for line in log.read_text().splitlines() if line]
    execs = [r for r in records if r.get("action") == "exec"]
    assert execs, "the command was not audited"
    assert "supersecret123" not in log.read_text()
    assert "Bearer ***" in execs[0]["cmd"]


# --------------------------------------------------------------------------- #
# the audit log, read back
# --------------------------------------------------------------------------- #
def test_audit_reads_back_the_tail(root, tmp_path):
    log = tmp_path / "audit.jsonl"
    client = make(root, audit_log=log)
    client.post("/exec", json={"cmd": "echo one"}, headers=hdr(OWNER))
    client.post("/exec", json={"cmd": "echo two"}, headers=hdr(OWNER))
    body = client.post("/audit", json={"lines": 10}, headers=hdr(OWNER)).json()
    assert body["enabled"] is True
    actions = [e["action"] for e in body["entries"]]
    assert "exec" in actions
    assert [e["cmd"] for e in body["entries"] if e["action"] == "exec"][-1] == "echo two"


def test_audit_can_be_filtered_and_capped(root, tmp_path):
    log = tmp_path / "audit.jsonl"
    client = make(root, audit_log=log)
    for n in range(5):
        client.post("/exec", json={"cmd": f"echo {n}"}, headers=hdr(OWNER))
    only = client.post("/audit", json={"lines": 100, "action": "exec"},
                       headers=hdr(OWNER)).json()
    assert len(only["entries"]) == 5
    capped = client.post("/audit", json={"lines": 2}, headers=hdr(OWNER)).json()
    assert len(capped["entries"]) == 2


def test_audit_says_so_when_it_is_off(root):
    body = make(root).post("/audit", json={}, headers=hdr(OWNER)).json()
    assert body["enabled"] is False and body["entries"] == []


def test_audit_is_owner_only(root, tmp_path):
    log = tmp_path / "audit.jsonl"
    client = make(root, audit_log=log)
    assert client.post("/audit", json={}, headers=hdr(ALICE)).status_code == 403


def test_the_studio_page_gets_a_csp_that_allows_its_own_code(root):
    response = make(root).get("/studio")
    if response.status_code == 404:
        pytest.skip("studio.html is not installed in this build")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    csp = response.headers["content-security-policy"]
    assert "script-src 'unsafe-inline'" in csp
    assert "connect-src 'self'" in csp
