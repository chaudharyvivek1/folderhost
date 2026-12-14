"""Phase 8: what survives a crash, what stops a full disk, and backups.

Run with: pytest -q
"""

from __future__ import annotations

import json
import os
import tarfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.reliability import (
    Backup,
    DiskGuard,
    ProcessJournal,
    ReliabilityError,
    SpawnRecord,
    pid_alive,
)

TOKEN = "test-token-1234567890"


def hdr() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hello\n", encoding="utf-8")
    (box / "src").mkdir()
    (box / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    (box / "node_modules").mkdir()
    (box / "node_modules" / "big.js").write_text("x" * 1000, encoding="utf-8")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# the journal
# --------------------------------------------------------------------------- #
def test_a_record_survives_a_restart(tmp_path):
    path = tmp_path / "processes.json"
    first = ProcessJournal(path)
    first.remember(SpawnRecord(id="abc", pid=os.getpid(), name="x", cmd="sleep 9",
                               cwd="/tmp", started_at=time.time()))
    again = ProcessJournal(path)
    assert [r.id for r in again.records()] == ["abc"]
    assert again.records()[0].cmd == "sleep 9"


def test_reconcile_says_what_is_still_alive(tmp_path):
    journal = ProcessJournal(tmp_path / "processes.json")
    journal.remember(SpawnRecord(id="me", pid=os.getpid(), name="self", cmd="x",
                                 cwd="/tmp", started_at=time.time()))
    journal.remember(SpawnRecord(id="gone", pid=999_999_999, name="ghost",
                                 cmd="x", cwd="/tmp", started_at=time.time()))
    found = {row["id"]: row["alive"] for row in journal.reconcile()}
    assert found["me"] is True
    assert found["gone"] is False


def test_forgetting_a_record_rewrites_the_file(tmp_path):
    path = tmp_path / "processes.json"
    journal = ProcessJournal(path)
    journal.remember(SpawnRecord(id="abc", pid=1, name="x", cmd="x", cwd="/tmp",
                                 started_at=time.time()))
    journal.forget("abc")
    assert json.loads(path.read_text())["processes"] == []


def test_a_dead_pid_is_not_alive():
    assert pid_alive(999_999_999) is False
    assert pid_alive(0) is False


def test_spawning_is_journalled_over_http(root):
    client = make(root, allow_spawn=True)
    client.post("/spawn", json={"cmd": "python -c \"import time; time.sleep(20)\"",
                                "name": "sleeper"}, headers=hdr())
    orphans = client.post("/orphans", json={}, headers=hdr()).json()["orphans"]
    assert [o["name"] for o in orphans] == ["sleeper"]
    assert orphans[0]["alive"] is True
    for job in client.post("/processes", json={}, headers=hdr()).json()["processes"]:
        if job["running"]:
            client.post("/kill", json={"id": job["id"]}, headers=hdr())


# --------------------------------------------------------------------------- #
# the disk floor
# --------------------------------------------------------------------------- #
def test_the_guard_passes_when_there_is_room(root):
    guard = DiskGuard(root, min_free_mb=1)
    guard.check()                      # no exception


def test_the_guard_refuses_when_the_floor_is_absurd(root):
    guard = DiskGuard(root, min_free_mb=10 ** 9)      # a petabyte free, please
    with pytest.raises(ReliabilityError) as exc:
        guard.check()
    assert "MB free" in str(exc.value)


def test_a_full_disk_refuses_a_write(root):
    client = make(root, min_free_mb=10 ** 9)
    response = client.post("/write", json={"path": "x.txt", "content": "y"},
                           headers=hdr())
    assert response.status_code == 507
    assert not (root / "x.txt").exists()


def test_quota_reports_the_floor(root):
    body = make(root, min_free_mb=100).post("/quota", json={}, headers=hdr()).json()
    assert body["floor_bytes"] == 100 * 1024 * 1024
    assert body["ok"] is True and body["free_bytes"] > 0


# --------------------------------------------------------------------------- #
# backups
# --------------------------------------------------------------------------- #
def test_a_backup_contains_the_workspace_and_not_its_state(root):
    backup = Backup(root)
    made = backup.create()
    with tarfile.open(made["path"]) as archive:
        names = archive.getnames()
    assert "hello.txt" in names and "src/app.py" in names
    assert not any(n.startswith(".folderhost") for n in names)
    assert not any(n.startswith("node_modules") for n in names)
    assert made["files"] == 2


def test_backups_are_listed_newest_first_and_pruned(root):
    backup = Backup(root, keep=2)
    first = backup.create()["name"]
    time.sleep(0.01)
    second = backup.create()["name"]
    time.sleep(0.01)
    third = backup.create()["name"]
    names = [row["name"] for row in backup.list()]
    assert names[0] == third and len(names) == 2
    assert first not in names and second in names


def test_a_backup_name_cannot_be_a_path(root):
    backup = Backup(root)
    with pytest.raises(ReliabilityError):
        backup.path_of("../../etc/passwd")


def test_backups_over_http(root):
    client = make(root)
    made = client.post("/backup", json={}, headers=hdr()).json()
    assert made["files"] == 2 and made["bytes"] > 0
    listing = client.post("/backups", json={}, headers=hdr()).json()
    assert [b["name"] for b in listing["backups"]] == [made["name"]]
    removed = client.post("/backup/delete", json={"name": made["name"]},
                          headers=hdr()).json()
    assert removed["deleted"] is True
    assert client.post("/backups", json={}, headers=hdr()).json()["backups"] == []


def test_deleting_a_backup_that_is_not_there_is_404(root):
    assert make(root).post("/backup/delete", json={"name": "nope.tar.gz"},
                           headers=hdr()).status_code == 404
