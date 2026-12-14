"""Phase 7: the job queue, leases that survive a restart, and hash conflicts.

Run with: pytest -q
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.agents import LockTable
from folderhost.api import create_app
from folderhost.config import Config
from folderhost.jobs import CLAIMED, DONE, FAILED, QUEUED, JobError, JobStore

TOKEN = "test-token-1234567890"
ALICE = "alice-token-1234567890"
BOB = "bob-token-1234567890"


def hdr(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}:developer",
                                       f"bob:{BOB}:developer"))
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# the store
# --------------------------------------------------------------------------- #
def test_a_job_is_added_and_claimed_once(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.add("first", {"n": 1})
    store.add("second")
    a = store.claim("alice")
    b = store.claim("bob")
    assert (a.title, b.title) == ("first", "second")
    assert store.claim("carol") is None          # nothing left


def test_the_queue_survives_a_restart(tmp_path):
    path = tmp_path / "jobs.json"
    JobStore(path).add("survive me", {"k": "v"})
    again = JobStore(path)
    assert [j.title for j in again.list()] == ["survive me"]
    assert again.list()[0].payload == {"k": "v"}


def test_a_claim_survives_a_restart_too(tmp_path):
    path = tmp_path / "jobs.json"
    first = JobStore(path)
    first.add("held")
    first.claim("alice", lease_s=600)
    again = JobStore(path)
    job = again.list()[0]
    assert job.state == CLAIMED and job.claimed_by == "alice"


def test_an_expired_lease_goes_back_to_the_queue(tmp_path):
    store = JobStore(tmp_path / "jobs.json", default_lease=5)
    store.add("short lease")
    claimed = store.claim("alice", lease_s=5)
    assert claimed.claimed_by == "alice"
    claimed.claimed_at -= 10          # pretend the lease ran out
    assert store.list()[0].state == QUEUED
    assert store.claim("bob").claimed_by == "bob"


def test_only_the_holder_can_complete(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.add("mine")
    job = store.claim("alice", lease_s=600)
    with pytest.raises(JobError):
        store.complete(job.id, "bob")
    done = store.complete(job.id, "alice", {"ok": True})
    assert done.state == DONE and done.result == {"ok": True}


def test_a_failure_can_retry_or_stop(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.add("flaky")
    job = store.claim("alice", lease_s=600)
    retried = store.fail(job.id, "alice", "boom", retry=True)
    assert retried.state == QUEUED and retried.attempts == 1
    again = store.claim("alice", lease_s=600)
    stopped = store.fail(again.id, "alice", "boom again", retry=False)
    assert stopped.state == FAILED and stopped.attempts == 2


def test_release_hands_it_back_without_a_failure(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.add("give it back")
    job = store.claim("alice", lease_s=600)
    released = store.release(job.id, "alice")
    assert released.state == QUEUED and released.error == ""


def test_stats_count_every_state(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.add("a")
    store.add("b")
    job = store.claim("alice", lease_s=600)
    store.complete(job.id, "alice")
    assert store.stats() == {QUEUED: 1, CLAIMED: 0, DONE: 1, FAILED: 0}


def test_a_job_needs_a_title_and_a_unique_id(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    with pytest.raises(JobError):
        store.add("   ")
    store.add("one", job_id="fixed")
    with pytest.raises(JobError):
        store.add("two", job_id="fixed")


# --------------------------------------------------------------------------- #
# over HTTP
# --------------------------------------------------------------------------- #
def test_the_queue_over_http(root):
    client = make(root)
    added = client.post("/jobs", json={"title": "build", "payload": {"dir": "web"}},
                        headers=hdr(TOKEN)).json()["job"]
    assert added["state"] == QUEUED

    claimed = client.post("/jobs/claim", json={"lease_s": 600},
                          headers=hdr(ALICE)).json()["job"]
    assert claimed["claimed_by"] == "alice" and claimed["lease_left_s"] > 0

    done = client.post("/jobs/complete", json={"id": claimed["id"],
                                               "result": {"ok": True}},
                       headers=hdr(ALICE)).json()["job"]
    assert done["state"] == DONE

    listing = client.post("/jobs/list", json={}, headers=hdr(TOKEN)).json()
    assert listing["stats"][DONE] == 1


def test_an_empty_queue_claims_nothing(root):
    body = make(root).post("/jobs/claim", json={}, headers=hdr(ALICE)).json()
    assert body["job"] is None


def test_a_viewer_cannot_claim_work(root):
    client = make(root, named_tokens=("eve:eve-token-1234567890:viewer",))
    response = client.post("/jobs/claim", json={},
                           headers=hdr("eve-token-1234567890"))
    assert response.status_code == 403


def test_the_queue_can_be_switched_off(root):
    client = make(root, jobs=False)
    assert client.post("/jobs", json={"title": "x"},
                       headers=hdr(TOKEN)).status_code == 404


# --------------------------------------------------------------------------- #
# leases survive a restart
# --------------------------------------------------------------------------- #
def test_locks_survive_a_restart(tmp_path):
    path = tmp_path / "locks.json"
    first = LockTable(ttl_s=600, path=path)
    first.acquire("src", "alice", note="building")
    again = LockTable(ttl_s=600, path=path)
    holder = again.holder("src/app.py")
    assert holder is not None and holder.agent == "alice"


def test_an_expired_lock_is_not_reloaded(tmp_path):
    """A lease that ran out while the server was down stays dead."""
    path = tmp_path / "locks.json"
    first = LockTable(ttl_s=60, path=path)
    first.acquire("src", "alice")
    # age the file rather than the object, so the reload sees an expired lease
    import json as _json
    raw = _json.loads(path.read_text())
    raw["locks"][0]["created_at"] -= 3600
    path.write_text(_json.dumps(raw))
    assert LockTable(ttl_s=60, path=path).holder("src") is None


# --------------------------------------------------------------------------- #
# content-hash conflicts
# --------------------------------------------------------------------------- #
def test_read_publishes_the_hash(root):
    body = make(root).post("/read", json={"path": "hello.txt"},
                           headers=hdr(TOKEN)).json()
    assert len(body["sha256"]) == 64


def test_a_matching_hash_lets_the_write_through(root):
    client = make(root)
    read = client.post("/read", json={"path": "hello.txt"}, headers=hdr(TOKEN)).json()
    written = client.post("/write", json={"path": "hello.txt", "content": "second\n",
                                          "if_sha256": read["sha256"]},
                          headers=hdr(TOKEN))
    assert written.status_code == 200


def test_a_stale_hash_is_a_409_that_names_both(root):
    client = make(root)
    read = client.post("/read", json={"path": "hello.txt"}, headers=hdr(TOKEN)).json()
    client.post("/write", json={"path": "hello.txt", "content": "someone else\n"},
                headers=hdr(TOKEN))
    clash = client.post("/write", json={"path": "hello.txt", "content": "mine\n",
                                        "if_sha256": read["sha256"]},
                        headers=hdr(TOKEN))
    assert clash.status_code == 409
    assert read["sha256"] in clash.json()["detail"]
    assert (root / "hello.txt").read_text() == "someone else\n"


def test_a_hash_for_a_file_that_does_not_exist_yet(root):
    client = make(root)
    empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert client.post("/write", json={"path": "new.txt", "content": "x",
                                       "if_sha256": empty},
                       headers=hdr(TOKEN)).status_code == 200


# --------------------------------------------------------------------------- #
# one agent cannot take every slot
# --------------------------------------------------------------------------- #
def test_a_per_agent_ceiling_is_enforced(root):
    import threading
    client = make(root, max_per_agent=1, max_concurrency=2)
    started = threading.Event()

    def slow():
        started.set()
        client.post("/exec", json={"cmd": "python -c \"import time; time.sleep(3)\"",
                                   "timeout": 20}, headers=hdr(ALICE))

    thread = threading.Thread(target=slow, daemon=True)
    thread.start()
    started.wait(5)
    time.sleep(0.3)
    second = client.post("/exec", json={"cmd": "echo hi"}, headers=hdr(ALICE))
    thread.join(timeout=20)
    assert second.status_code == 429
    assert "already has" in second.json()["detail"]
