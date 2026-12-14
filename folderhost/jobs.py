"""A task queue that survives a restart.

Three agents pointed at one folder do not need a message bus; they need a place
to put work, a way to take exactly one item each, and a lease that expires when
the agent holding it dies. That is this file.

Deliberately small:

* **A JSON file, not a broker.** A list of jobs does not justify Redis, and a
  queue nobody else can read is easier to reason about when it goes wrong.
* **Claim, not push.** An agent asks for the next job and gets one, with a lease
  in seconds. Nothing is delivered to a process that is not asking.
* **Expiry is lazy.** A lease that runs out returns the job to the queue the
  next time anybody touches the store — no sweeper thread, no timer to leak.
* **Attempts are counted.** A job that keeps failing is visible as such instead
  of cycling for ever.
* **A job can belong to somebody.** An owner is optional, and an unowned job
  behaves exactly as it always has - open to the first agent that asks.  Set an
  owner and only that identity may claim the job or close it out, which is what
  you want for work addressed to a named agent rather than to the pool.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

QUEUED = "queued"
CLAIMED = "claimed"
DONE = "done"
FAILED = "failed"

STATES = (QUEUED, CLAIMED, DONE, FAILED)

#: Finished jobs kept for history.  Old ones are dropped, oldest first.
KEEP_FINISHED = 200


class JobError(ValueError):
    pass


#: Longest owner identity kept.  A name, not a paragraph.
MAX_OWNER = 100


def _clean_owner(owner: str | None) -> str:
    """Normalise an owner: stripped, capped, and ``""`` for "nobody"."""
    return (str(owner).strip()[:MAX_OWNER] if owner else "")


def _check_owner(job: "Job", agent: str) -> None:
    """Refuse a close-out by anybody but the owner, naming the owner.

    An unowned job passes, which is the behaviour every caller had before
    owners existed.
    """
    if job.owned_by_other(agent or ""):
        raise JobError(
            f"job {job.id} belongs to {job.owner}; "
            f"{agent or 'nobody'} may not touch it"
        )


@dataclass
class Job:
    id: str
    title: str
    payload: dict = field(default_factory=dict)
    state: str = QUEUED
    created_at: float = field(default_factory=time.time)
    claimed_by: str = ""
    claimed_at: float = 0.0
    lease_s: int = 0
    attempts: int = 0
    finished_at: float = 0.0
    result: Any = None
    error: str = ""
    #: The identity this job belongs to, or ``""`` for open work.  Assigned when
    #: the job is added and never changed: an owner is a promise about who may
    #: touch the job, not a record of who happened to pick it up.
    owner: str = ""

    # ------------------------------------------------------------------ shape
    @property
    def lease_left(self) -> int:
        if self.state != CLAIMED or not self.lease_s:
            return 0
        return max(0, int(round(self.claimed_at + self.lease_s - time.time())))

    @property
    def expired(self) -> bool:
        return self.state == CLAIMED and self.lease_left <= 0

    @property
    def open_to_all(self) -> bool:
        """True for work nobody owns - the queue as it behaved before owners."""
        return not self.owner

    def owned_by_other(self, agent: str) -> bool:
        """True when this job belongs to somebody other than ``agent``."""
        return bool(self.owner) and self.owner != (agent or "")

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "payload": self.payload,
            "state": self.state,
            "created_at": self.created_at,
            "age_s": round(time.time() - self.created_at, 1),
            "claimed_by": self.claimed_by,
            "lease_left_s": self.lease_left,
            "attempts": self.attempts,
            "owner": self.owner,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
        }

    def to_disk(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


class JobStore:
    """Jobs on disk, with the lease clock in memory."""

    def __init__(self, path: Path | None, default_lease: int = 300) -> None:
        self.path = Path(path) if path else None
        self.default_lease = max(5, int(default_lease))
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._load()

    # ---------------------------------------------------------------- storage
    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for entry in raw.get("jobs", []) if isinstance(raw, dict) else []:
            try:
                job = Job(**{k: entry[k] for k in entry
                             if k in Job.__dataclass_fields__})
            except (TypeError, ValueError):
                continue
            if job.state not in STATES:
                continue
            self._jobs[job.id] = job

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"jobs": [j.to_disk() for j in self._jobs.values()]}
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, self.path)

    def _reap(self) -> None:
        """A lease that ran out goes back to the queue."""
        changed = False
        for job in self._jobs.values():
            if job.expired:
                job.state = QUEUED
                job.claimed_by = ""
                job.claimed_at = 0.0
                job.lease_s = 0
                changed = True
        if changed:
            self._save()

    def _trim(self) -> None:
        finished = [j for j in self._jobs.values() if j.state in (DONE, FAILED)]
        if len(finished) <= KEEP_FINISHED:
            return
        finished.sort(key=lambda j: j.finished_at or j.created_at)
        for job in finished[: len(finished) - KEEP_FINISHED]:
            self._jobs.pop(job.id, None)

    # ------------------------------------------------------------------- read
    def get(self, job_id: str) -> Job:
        with self._lock:
            self._reap()
            job = self._jobs.get(job_id)
        if job is None:
            raise JobError(f"unknown job: {job_id}")
        return job

    def list(self, state: str | None = None,
             owner: str | None = None) -> list[Job]:
        """Jobs, oldest first.

        ``state`` filters on the lifecycle state.  ``owner`` filters on the
        identity the job belongs to; pass ``owner=""`` for the unowned jobs
        only, or leave it as ``None`` for every job regardless of owner.
        """
        with self._lock:
            self._reap()
            jobs = [j for j in self._jobs.values()
                    if (state is None or j.state == state)
                    and (owner is None or j.owner == owner)]
            return sorted(jobs, key=lambda j: j.created_at)

    def stats(self) -> dict:
        with self._lock:
            self._reap()
            counts = {state: 0 for state in STATES}
            for job in self._jobs.values():
                counts[job.state] = counts.get(job.state, 0) + 1
        return counts

    # ------------------------------------------------------------------ write
    def add(self, title: str, payload: dict | None = None,
            job_id: str | None = None, owner: str | None = None) -> Job:
        """Put a job in the queue.

        ``owner`` names the identity the job belongs to.  Left out or empty,
        the job is open to any agent - exactly the pre-Phase-14 behaviour.
        """
        title = (title or "").strip()
        if not title:
            raise JobError("a job needs a title")
        with self._lock:
            self._reap()
            ident = (job_id or "").strip() or secrets.token_hex(4)
            if ident in self._jobs:
                raise JobError(f"a job with id {ident} already exists")
            job = Job(id=ident, title=title[:200], payload=payload or {},
                      owner=_clean_owner(owner))
            self._jobs[job.id] = job
            self._trim()
            self._save()
            return job

    def claim(self, agent: str, lease_s: int | None = None) -> Job | None:
        """Take the oldest queued job this agent is allowed to take.

        A job owned by somebody else is skipped, not failed: one agent asking
        for work must not be stopped by another agent's queue.
        """
        lease = max(5, int(lease_s or self.default_lease))
        agent = agent or ""
        with self._lock:
            self._reap()
            for job in sorted(self._jobs.values(), key=lambda j: j.created_at):
                if job.state == QUEUED and not job.owned_by_other(agent):
                    job.state = CLAIMED
                    job.claimed_by = agent
                    job.claimed_at = time.time()
                    job.lease_s = lease
                    job.attempts += 1
                    self._save()
                    return job
        return None

    def complete(self, job_id: str, agent: str, result: Any = None) -> Job:
        with self._lock:
            job = self.get(job_id)
            _check_owner(job, agent)
            if job.state == DONE:
                return job
            if job.state == CLAIMED and job.claimed_by and job.claimed_by != agent:
                raise JobError(f"job {job_id} is leased to {job.claimed_by}")
            job.state = DONE
            job.result = result
            job.error = ""
            job.finished_at = time.time()
            job.lease_s = 0
            self._save()
            return job

    def fail(self, job_id: str, agent: str, error: str = "",
             retry: bool = True) -> Job:
        with self._lock:
            job = self.get(job_id)
            _check_owner(job, agent)
            if job.state == CLAIMED and job.claimed_by and job.claimed_by != agent:
                raise JobError(f"job {job_id} is leased to {job.claimed_by}")
            job.error = (error or "")[:2000]
            job.finished_at = time.time()
            job.lease_s = 0
            if retry:
                job.state = QUEUED
                job.claimed_by = ""
                job.claimed_at = 0.0
            else:
                job.state = FAILED
            self._save()
            return job

    def release(self, job_id: str, agent: str) -> Job:
        """Hand a claimed job back without recording a failure."""
        with self._lock:
            job = self.get(job_id)
            _check_owner(job, agent)
            if job.state == CLAIMED and job.claimed_by and job.claimed_by != agent:
                raise JobError(f"job {job_id} is leased to {job.claimed_by}")
            if job.state == CLAIMED:
                job.state = QUEUED
                job.claimed_by = ""
                job.claimed_at = 0.0
                job.lease_s = 0
                self._save()
            return job
