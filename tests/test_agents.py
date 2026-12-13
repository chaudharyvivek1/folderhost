"""Tests for named tokens, advisory locks and optimistic writes.

Run with: pytest -q
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.agents import Locked, LockTable, TokenBook
from folderhost.api import create_app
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
    (box / "shared.txt").write_text("original\n")
    (box / "src").mkdir()
    (box / "src" / "app.py").write_text("print(1)\n")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}", f"bob:{BOB}"))
    return TestClient(create_app(Config(root=root, token=OWNER, **kwargs)))


# --------------------------------------------------------------------------- #
# the token book
# --------------------------------------------------------------------------- #
def test_token_book_resolves_names():
    book = TokenBook(OWNER, (f"alice:{ALICE}", f"bob:{BOB}"))
    assert book.resolve(OWNER) == "owner"
    assert book.resolve(ALICE) == "alice"
    assert book.resolve(BOB) == "bob"
    assert book.resolve("nope") is None
    assert book.resolve(None) is None
    assert book.resolve("") is None
    assert book.names == ["alice", "bob", "owner"]


def test_both_tokens_work_over_http(root):
    client = make(root)
    assert client.post("/read", json={"path": "shared.txt"},
                       headers=hdr(ALICE)).status_code == 200
    assert client.post("/read", json={"path": "shared.txt"},
                       headers=hdr(BOB)).status_code == 200
    assert client.post("/read", json={"path": "shared.txt"},
                       headers=hdr(OWNER)).status_code == 200
    assert client.post("/read", json={"path": "shared.txt"},
                       headers=hdr("wrong")).status_code == 401


def test_the_audit_log_names_the_agent(root, tmp_path):
    log = tmp_path / "audit.jsonl"
    client = make(root, audit_log=log)
    client.post("/write", json={"path": "shared.txt", "content": "by alice\n"},
                headers=hdr(ALICE))
    client.post("/write", json={"path": "shared.txt", "content": "by bob\n"},
                headers=hdr(BOB))
    records = [json.loads(line) for line in log.read_text().splitlines() if line]
    writes = [r for r in records if r.get("action") == "write"]
    assert [r["agent"] for r in writes] == ["alice", "bob"]


# --------------------------------------------------------------------------- #
# optimistic writes
# --------------------------------------------------------------------------- #
def test_write_with_the_right_mtime_succeeds(root):
    client = make(root)
    path = root / "shared.txt"
    mtime = int(path.stat().st_mtime)
    response = client.post("/write", json={"path": "shared.txt", "content": "new\n",
                                           "if_mtime": mtime}, headers=hdr(ALICE))
    assert response.status_code == 200
    assert path.read_text() == "new\n"


def test_a_stale_mtime_is_a_conflict_not_an_overwrite(root):
    client = make(root)
    path = root / "shared.txt"
    stale = int(path.stat().st_mtime) - 60
    path.write_text("bob was here\n")          # somebody else got there first
    response = client.post("/write", json={"path": "shared.txt",
                                           "content": "alice overwrites\n",
                                           "if_mtime": stale}, headers=hdr(ALICE))
    assert response.status_code == 409
    assert "changed since you read it" in response.json()["detail"]
    assert path.read_text() == "bob was here\n"      # nothing was lost


def test_creating_a_file_declares_mtime_zero(root):
    client = make(root)
    ok = client.post("/write", json={"path": "fresh.txt", "content": "x",
                                     "if_mtime": 0}, headers=hdr(ALICE))
    assert ok.status_code == 200
    again = client.post("/write", json={"path": "fresh.txt", "content": "y",
                                        "if_mtime": 0}, headers=hdr(BOB))
    assert again.status_code == 409


# --------------------------------------------------------------------------- #
# locks
# --------------------------------------------------------------------------- #
def test_lock_table_covers_children():
    table = LockTable(ttl_s=60)
    table.acquire("src", "alice")
    with pytest.raises(Locked):
        table.check("src/app.py", "bob")
    table.check("src/app.py", "alice")      # the holder is never blocked
    table.check("other/file.py", "bob")     # outside the lock


def test_lock_table_expires():
    table = LockTable(ttl_s=1)
    table.acquire("shared.txt", "alice")
    assert table.holder("shared.txt") is not None
    time.sleep(1.1)
    assert table.holder("shared.txt") is None


def test_lock_over_http_and_refusal_for_the_other_agent(root):
    client = make(root)
    held = client.post("/lock", json={"path": "shared.txt", "ttl_s": 60,
                                      "note": "running tests"}, headers=hdr(ALICE))
    assert held.status_code == 200
    assert held.json()["agent"] == "alice"

    blocked = client.post("/write", json={"path": "shared.txt", "content": "x"},
                          headers=hdr(BOB))
    assert blocked.status_code == 423
    assert "locked by alice" in blocked.json()["detail"]

    assert client.post("/write", json={"path": "shared.txt", "content": "mine\n"},
                       headers=hdr(ALICE)).status_code == 200


def test_locks_can_be_listed_and_released(root):
    client = make(root)
    client.post("/lock", json={"path": "src", "ttl_s": 60}, headers=hdr(ALICE))
    listed = client.post("/locks", json={}, headers=hdr(BOB)).json()
    assert [l["path"] for l in listed["locks"]] == ["src"]
    assert listed["agent"] == "bob"

    assert client.post("/unlock", json={"path": "src"},
                       headers=hdr(BOB)).json()["released"] is False
    assert client.post("/unlock", json={"path": "src"},
                       headers=hdr(ALICE)).json()["released"] is True
    assert client.post("/locks", json={}, headers=hdr(ALICE)).json()["locks"] == []


def test_a_second_agent_cannot_take_a_held_lock(root):
    client = make(root)
    client.post("/lock", json={"path": "shared.txt"}, headers=hdr(ALICE))
    clash = client.post("/lock", json={"path": "shared.txt"}, headers=hdr(BOB))
    assert clash.status_code == 423
    assert "already locked by alice" in clash.json()["detail"]


def test_the_same_agent_can_refresh_its_lock(root):
    client = make(root)
    first = client.post("/lock", json={"path": "shared.txt", "ttl_s": 30},
                        headers=hdr(ALICE)).json()
    second = client.post("/lock", json={"path": "shared.txt", "ttl_s": 120},
                         headers=hdr(ALICE)).json()
    assert second["ttl_s"] == 120
    assert second["expires_in_s"] >= first["expires_in_s"]


def test_delete_respects_a_lock(root):
    client = make(root)
    client.post("/lock", json={"path": "src", "ttl_s": 60}, headers=hdr(ALICE))
    response = client.post("/delete", json={"path": "src/app.py"}, headers=hdr(BOB))
    assert response.status_code == 423
    assert (root / "src" / "app.py").exists()


def test_locks_can_be_switched_off(root):
    client = make(root, locks=False)
    client.post("/lock", json={"path": "shared.txt"}, headers=hdr(ALICE))
    assert client.post("/write", json={"path": "shared.txt", "content": "x"},
                       headers=hdr(BOB)).status_code == 200
