"""Phase 14: a job can belong to somebody.

An unowned job is the queue exactly as it was in Phase 7 - open to whoever asks
first.  An owned job is addressed work: only that identity may claim it, and
only that identity may complete, fail or release it.

Run with: pytest -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.jobs import (CLAIMED, DONE, FAILED, QUEUED, JobError, JobStore)

TOKEN = "test-token-1234567890"
ALICE = "alice-token-1234567890"
BOB = "bob-token-1234567890"


def hdr(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.json")


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}:developer",
                                       f"bob:{BOB}:developer"))
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# an owned job is refused to everybody else
# --------------------------------------------------------------------------- #
def test_an_owned_job_cannot_be_claimed_by_another_agent(store):
    store.add("mine", owner="alice")
    assert store.claim("bob") is None
    claimed = store.claim("alice")
    assert claimed is not None and claimed.title == "mine"
    assert claimed.claimed_by == "alice" and claimed.owner == "alice"


def test_an_owned_job_cannot_be_completed_by_another_agent(store):
    job = store.add("mine", owner="alice")
    store.claim("alice", lease_s=600)
    with pytest.raises(JobError) as caught:
        store.complete(job.id, "bob", {"ok": True})
    assert "alice" in str(caught.value)          # the refusal names the owner
    assert store.get(job.id).state == CLAIMED


def test_an_owned_job_cannot_be_failed_by_another_agent(store):
    job = store.add("mine", owner="alice")
    store.claim("alice", lease_s=600)
    with pytest.raises(JobError) as caught:
        store.fail(job.id, "bob", "not mine to fail")
    assert "alice" in str(caught.value)
    assert store.get(job.id).state == CLAIMED


def test_an_owned_job_cannot_be_released_by_another_agent(store):
    job = store.add("mine", owner="alice")
    store.claim("alice", lease_s=600)
    with pytest.raises(JobError) as caught:
        store.release(job.id, "bob")
    assert "alice" in str(caught.value)
    assert store.get(job.id).claimed_by == "alice"


def test_the_owner_can_still_do_all_three(store):
    job = store.add("mine", owner="alice")
    store.claim("alice", lease_s=600)
    assert store.release(job.id, "alice").state == QUEUED
    store.claim("alice", lease_s=600)
    assert store.fail(job.id, "alice", "boom").state == QUEUED
    store.claim("alice", lease_s=600)
    done = store.complete(job.id, "alice", {"ok": True})
    assert done.state == DONE and done.result == {"ok": True}


def test_an_expired_lease_does_not_hand_an_owned_job_to_anybody(store):
    """The owner is a promise about who may touch it, not about who holds it."""
    job = store.add("mine", owner="alice")
    claimed = store.claim("alice", lease_s=5)
    claimed.claimed_at -= 60                     # the lease runs out
    assert store.list()[0].state == QUEUED
    assert store.claim("bob") is None
    assert store.claim("alice").id == job.id


def test_an_owned_job_refused_to_a_nobody(store):
    """An empty identity is not the owner of anything."""
    store.add("mine", owner="alice")
    assert store.claim("") is None


# --------------------------------------------------------------------------- #
# an unowned job is untouched by all of this
# --------------------------------------------------------------------------- #
def test_an_unowned_job_is_still_claimable_by_anyone(store):
    store.add("open work")
    assert store.claim("bob").claimed_by == "bob"
    store.add("more open work")
    assert store.claim("alice").claimed_by == "alice"
    store.add("and more")
    assert store.claim("carol").claimed_by == "carol"


def test_an_unowned_job_can_be_closed_out_by_whoever_holds_it(store):
    job = store.add("open work")
    store.claim("bob", lease_s=600)
    assert store.complete(job.id, "bob").state == DONE
    job2 = store.add("open again")
    store.claim("alice", lease_s=600)
    assert store.release(job2.id, "alice").state == QUEUED
    job3 = store.add("open once more")
    store.claim("bob", lease_s=600)
    assert store.fail(job3.id, "bob", "boom", retry=False).state == FAILED


def test_claim_skips_somebody_elses_job_and_takes_the_next_open_one(store):
    store.add("alice's", owner="alice")
    store.add("nobody's")
    got = store.claim("bob")
    assert got.title == "nobody's"
    # alice's job is still queued, untouched, for alice
    assert [j.title for j in store.list(QUEUED)] == ["alice's"]


def test_claim_of_none_is_still_none_when_everything_is_owned(store):
    store.add("alice's", owner="alice")
    store.add("bob's", owner="bob")
    assert store.claim("carol") is None
    assert store.stats()[QUEUED] == 2


# --------------------------------------------------------------------------- #
# the owner is data: it persists, it filters, it shows
# --------------------------------------------------------------------------- #
def test_the_owner_survives_a_restart(tmp_path):
    path = tmp_path / "jobs.json"
    JobStore(path).add("mine", owner="alice")
    again = JobStore(path)
    assert again.list()[0].owner == "alice"
    assert again.claim("bob") is None
    assert again.claim("alice").owner == "alice"


def test_list_filters_by_owner(store):
    store.add("alice's", owner="alice")
    store.add("alice's other", owner="alice")
    store.add("open")
    assert [j.title for j in store.list(owner="alice")] == ["alice's",
                                                           "alice's other"]
    assert [j.title for j in store.list(owner="")] == ["open"]
    assert len(store.list()) == 3                       # no filter, everything
    store.add("bob's", owner="bob")
    assert [j.title for j in store.list(owner="bob")] == ["bob's"]
    assert store.list(state=QUEUED, owner="alice") != []


def test_list_owner_and_state_together(store):
    job = store.add("alice's", owner="alice")
    store.claim("alice", lease_s=600)
    store.complete(job.id, "alice")
    assert store.list(state=DONE, owner="alice")[0].state == DONE
    assert store.list(state=QUEUED, owner="alice") == []


def test_as_dict_publishes_the_owner(store):
    job = store.add("mine", owner="alice")
    assert job.as_dict()["owner"] == "alice"
    assert store.add("open").as_dict()["owner"] == ""


def test_an_owner_is_normalised(store):
    assert store.add("spaces", owner="  alice  ").owner == "alice"
    assert store.add("none", owner=None).owner == ""
    assert store.add("blank", owner="   ").owner == ""


def test_the_owner_reaches_the_json_file(store, tmp_path):
    store.add("mine", owner="alice")
    raw = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    assert raw["jobs"][0]["owner"] == "alice"


# --------------------------------------------------------------------------- #
# over HTTP, the behaviour an unowned job has always had
# --------------------------------------------------------------------------- #
def test_an_unowned_job_over_http_is_unchanged(root):
    client = make(root)
    added = client.post("/jobs", json={"title": "build"},
                        headers=hdr(TOKEN)).json()["job"]
    assert added["owner"] == ""
    claimed = client.post("/jobs/claim", json={"lease_s": 600},
                          headers=hdr(BOB)).json()["job"]
    assert claimed["claimed_by"] == "bob"
    done = client.post("/jobs/complete", json={"id": claimed["id"]},
                       headers=hdr(BOB)).json()["job"]
    assert done["state"] == DONE
    listing = client.post("/jobs/list", json={}, headers=hdr(TOKEN)).json()
    assert listing["jobs"][0]["owner"] == ""
