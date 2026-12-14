"""Tests for the endpoints a coding agent leans on: /stat, /patch and versions.

Run with: pytest -q
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config

TOKEN = "test-token-1234567890"
ALICE = "alice-token-1234567890"


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (box / "twice.txt").write_text("needle and needle\n", encoding="utf-8")
    (box / "src").mkdir()
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}:operator",))
    kwargs.setdefault("approvals", False)   # the gate has its own tests
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# /stat and the version on /read
# --------------------------------------------------------------------------- #
def test_stat_reports_size_and_version(root):
    body = make(root).post("/stat", json={"path": "app.py"}, headers=auth()).json()
    assert body["exists"] is True and body["is_file"] is True
    assert body["size"] == len((root / "app.py").read_bytes())
    assert body["mtime_ns"] == (root / "app.py").stat().st_mtime_ns
    assert body["mtime"] == int((root / "app.py").stat().st_mtime)


def test_stat_on_something_that_is_not_there(root):
    body = make(root).post("/stat", json={"path": "nope.txt"}, headers=auth()).json()
    assert body["exists"] is False and body["size"] == 0


def test_stat_respects_the_jail(root):
    assert make(root).post("/stat", json={"path": "../outside"},
                           headers=auth()).status_code == 403


def test_read_returns_the_version_it_read(root):
    body = make(root).post("/read", json={"path": "app.py"}, headers=auth()).json()
    assert body["mtime_ns"] == (root / "app.py").stat().st_mtime_ns
    assert "content" in body


# --------------------------------------------------------------------------- #
# optimistic writes at nanosecond precision
# --------------------------------------------------------------------------- #
def test_if_mtime_ns_catches_a_write_inside_the_same_second(root):
    client = make(root)
    seen = client.post("/stat", json={"path": "app.py"}, headers=auth()).json()["mtime_ns"]
    # somebody else writes, and fast enough that the seconds are identical
    (root / "app.py").write_text("changed\n", encoding="utf-8")
    response = client.post("/write", json={"path": "app.py", "content": "mine\n",
                                           "if_mtime_ns": seen}, headers=auth())
    assert response.status_code == 409
    assert "changed since you read it" in response.json()["detail"]
    assert (root / "app.py").read_text() == "changed\n"


def test_if_mtime_ns_accepts_the_current_version(root):
    client = make(root)
    seen = client.post("/stat", json={"path": "app.py"}, headers=auth()).json()["mtime_ns"]
    response = client.post("/write", json={"path": "app.py", "content": "mine\n",
                                           "if_mtime_ns": seen}, headers=auth())
    assert response.status_code == 200


# --------------------------------------------------------------------------- #
# /patch
# --------------------------------------------------------------------------- #
def test_patch_replaces_one_unique_occurrence(root):
    body = make(root).post("/patch", json={"path": "app.py", "old": "a - b",
                                           "new": "a + b"}, headers=auth()).json()
    assert body["replacements"] == 1
    assert "a + b" in (root / "app.py").read_text()
    assert body["mtime_ns"] == (root / "app.py").stat().st_mtime_ns


def test_patch_refuses_text_that_is_not_there(root):
    response = make(root).post("/patch", json={"path": "app.py", "old": "nowhere",
                                               "new": "x"}, headers=auth())
    assert response.status_code == 409
    assert "does not contain" in response.json()["detail"]
    assert (root / "app.py").read_text() == "def add(a, b):\n    return a - b\n"


def test_patch_refuses_to_guess_between_two_matches(root):
    response = make(root).post("/patch", json={"path": "twice.txt", "old": "needle",
                                               "new": "pin"}, headers=auth())
    assert response.status_code == 409
    assert "2 times" in response.json()["detail"]
    assert (root / "twice.txt").read_text() == "needle and needle\n"


def test_patch_can_replace_every_match_when_asked(root):
    body = make(root).post("/patch", json={"path": "twice.txt", "old": "needle",
                                           "new": "pin", "count": 0},
                           headers=auth()).json()
    assert body["replacements"] == 2
    assert (root / "twice.txt").read_text() == "pin and pin\n"


def test_patch_honours_a_lock(root):
    client = make(root)
    client.post("/lock", json={"path": "app.py"}, headers=auth(TOKEN))
    response = client.post("/patch", json={"path": "app.py", "old": "a - b",
                                           "new": "a + b"}, headers=auth(ALICE))
    assert response.status_code == 423


def test_patch_refuses_a_stale_version(root):
    client = make(root)
    seen = client.post("/stat", json={"path": "app.py"}, headers=auth()).json()["mtime_ns"]
    (root / "app.py").write_text("somebody else\n", encoding="utf-8")
    response = client.post("/patch", json={"path": "app.py", "old": "somebody",
                                           "new": "me", "if_mtime_ns": seen},
                           headers=auth())
    assert response.status_code == 409
    assert (root / "app.py").read_text() == "somebody else\n"


def test_patch_cannot_name_a_directory(root):
    assert make(root).post("/patch", json={"path": "src", "old": "a", "new": "b"},
                           headers=auth()).status_code == 404


# --------------------------------------------------------------------------- #
# deleting a symlink obeys the lock
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_deleting_a_symlink_respects_a_lock(root, tmp_path):
    (tmp_path / "outside.txt").write_text("outside\n")
    os.symlink(tmp_path / "outside.txt", root / "link.txt")
    client = make(root)
    client.post("/lock", json={"path": "link.txt"}, headers=auth(TOKEN))
    response = client.post("/delete", json={"path": "link.txt"}, headers=auth(ALICE))
    assert response.status_code == 423
    assert (root / "link.txt").is_symlink()
