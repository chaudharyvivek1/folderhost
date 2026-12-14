"""Tests for the two undo paths: trash instead of delete, history for writes.

Run with: pytest -q
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config

TOKEN = "test-token-1234567890"


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "keep.txt").write_text("important\n", encoding="utf-8")
    (box / "project").mkdir()
    (box / "project" / "app.py").write_text("print(1)\n", encoding="utf-8")
    (box / "project" / "deep").mkdir()
    (box / "project" / "deep" / "x.txt").write_text("x\n", encoding="utf-8")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)   # the gate has its own tests
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# trash
# --------------------------------------------------------------------------- #
def test_delete_moves_instead_of_unlinking(root):
    client = make(root)
    body = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    assert body["deleted"] is True and body["trashed"] is True
    assert body["trash_id"]
    assert not (root / "keep.txt").exists()
    assert body["bytes"] == len("important\n")

    entries = client.post("/trash", json={}, headers=auth()).json()
    assert [e["path"] for e in entries["entries"]] == ["keep.txt"]
    assert entries["entries"][0]["kind"] == "file"


def test_restore_puts_it_back(root):
    client = make(root)
    trashed = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    restored = client.post("/restore", json={"id": trashed["trash_id"]},
                           headers=auth()).json()
    assert restored["restored"] is True
    assert (root / "keep.txt").read_text() == "important\n"
    assert client.post("/trash", json={}, headers=auth()).json()["entries"] == []


def test_restore_refuses_to_clobber_a_new_file(root):
    client = make(root)
    trashed = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    (root / "keep.txt").write_text("newer\n", encoding="utf-8")
    clash = client.post("/restore", json={"id": trashed["trash_id"]}, headers=auth())
    assert clash.status_code == 409
    assert "overwrite" in clash.json()["detail"]
    assert (root / "keep.txt").read_text() == "newer\n"

    forced = client.post("/restore", json={"id": trashed["trash_id"],
                                           "overwrite": True}, headers=auth())
    assert forced.status_code == 200
    assert (root / "keep.txt").read_text() == "important\n"


def test_a_whole_folder_goes_to_trash_and_comes_back(root):
    client = make(root)
    trashed = client.post("/delete", json={"path": "project", "recursive": True},
                          headers=auth()).json()
    assert trashed["trashed"] is True
    assert not (root / "project").exists()

    client.post("/restore", json={"id": trashed["trash_id"]}, headers=auth())
    assert (root / "project" / "app.py").read_text() == "print(1)\n"
    assert (root / "project" / "deep" / "x.txt").read_text() == "x\n"


def test_purge_is_the_only_way_to_really_lose_it(root):
    client = make(root)
    trashed = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    purged = client.post("/purge", json={"id": trashed["trash_id"]}, headers=auth()).json()
    assert purged["purged"] is True
    assert client.post("/trash", json={}, headers=auth()).json()["entries"] == []
    missing = client.post("/restore", json={"id": trashed["trash_id"]}, headers=auth())
    assert missing.status_code == 404


def test_purge_all(root):
    client = make(root)
    client.post("/delete", json={"path": "keep.txt"}, headers=auth())
    client.post("/delete", json={"path": "project", "recursive": True}, headers=auth())
    result = client.post("/purge", json={"all": True}, headers=auth()).json()
    assert result["purged"] == 2
    assert client.post("/trash", json={}, headers=auth()).json()["bytes"] == 0


def test_trash_can_be_switched_off(root):
    client = make(root, trash=False)
    body = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    assert "trashed" not in body
    assert not (root / "keep.txt").exists()
    assert client.post("/trash", json={}, headers=auth()).json()["entries"] == []


def test_the_trash_is_not_reachable_through_the_file_api(root):
    client = make(root)
    trashed = client.post("/delete", json={"path": "keep.txt"}, headers=auth()).json()
    # the payload lives under .folderhost, which every file route refuses
    assert client.post("/read", json={"path": f".folderhost/trash/{trashed['trash_id']}/payload"},
                       headers=auth()).status_code == 403


# --------------------------------------------------------------------------- #
# history
# --------------------------------------------------------------------------- #
def test_write_keeps_the_previous_version(root):
    client = make(root)
    client.post("/write", json={"path": "keep.txt", "content": "second\n"}, headers=auth())
    history = client.post("/history", json={"path": "keep.txt"}, headers=auth()).json()
    assert len(history["versions"]) == 1
    assert history["versions"][0]["bytes"] == len("important\n")

    reverted = client.post("/revert", json={"path": "keep.txt",
                                            "id": history["versions"][0]["id"]},
                           headers=auth()).json()
    assert reverted["reverted_to"] == history["versions"][0]["id"]
    assert (root / "keep.txt").read_text() == "important\n"


def test_a_revert_is_itself_undoable(root):
    client = make(root)
    client.post("/write", json={"path": "keep.txt", "content": "second\n"}, headers=auth())
    first = client.post("/history", json={"path": "keep.txt"}, headers=auth()).json()["versions"][0]
    client.post("/revert", json={"path": "keep.txt", "id": first["id"]}, headers=auth())
    versions = client.post("/history", json={"path": "keep.txt"}, headers=auth()).json()["versions"]
    # the version that was current before the revert is still there
    assert len(versions) >= 2


def test_patch_keeps_the_previous_version(root):
    client = make(root)
    client.post("/patch", json={"path": "project/app.py", "old": "print(1)",
                                "new": "print(2)"}, headers=auth())
    assert (root / "project" / "app.py").read_text() == "print(2)\n"
    versions = client.post("/history", json={"path": "project/app.py"},
                           headers=auth()).json()["versions"]
    assert versions and versions[0]["bytes"] == len("print(1)\n")


def test_history_keeps_only_the_configured_number(root):
    client = make(root, history_keep=3)
    for n in range(6):
        client.post("/write", json={"path": "keep.txt", "content": f"v{n}\n"},
                    headers=auth())
    versions = client.post("/history", json={"path": "keep.txt"}, headers=auth()).json()["versions"]
    assert len(versions) == 3


def test_history_can_be_switched_off(root):
    client = make(root, history=False)
    client.post("/write", json={"path": "keep.txt", "content": "second\n"}, headers=auth())
    assert client.post("/history", json={"path": "keep.txt"},
                       headers=auth()).json()["versions"] == []


def test_appending_does_not_snapshot(root):
    client = make(root)
    client.post("/write", json={"path": "keep.txt", "content": "more\n", "append": True},
                headers=auth())
    assert client.post("/history", json={"path": "keep.txt"},
                       headers=auth()).json()["versions"] == []
    assert (root / "keep.txt").read_text() == "important\nmore\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_deleting_a_symlink_puts_the_link_in_the_trash(root, tmp_path):
    (tmp_path / "outside.txt").write_text("outside\n")
    os.symlink(tmp_path / "outside.txt", root / "link.txt")
    client = make(root)
    body = client.post("/delete", json={"path": "link.txt"}, headers=auth()).json()
    assert body["trashed"] is True
    assert not (root / "link.txt").is_symlink()
    assert (tmp_path / "outside.txt").exists()      # the target was never touched
    client.post("/restore", json={"id": body["trash_id"]}, headers=auth())
    assert (root / "link.txt").is_symlink()
