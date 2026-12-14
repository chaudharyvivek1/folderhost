# Several agents, one folder

Phase 7 is about what happens when more than one agent works at once. Three
pieces, each fixing something that used to be guesswork.

## 1. A queue that survives a restart

```bash
curl -sS $URL/jobs -H "Authorization: Bearer $TOK" -d '{"title":"build web","payload":{"dir":"web"}}'
curl -sS $URL/jobs/claim -H "Authorization: Bearer $TOK" -d '{"lease_s":600}'
curl -sS $URL/jobs/complete -H "Authorization: Bearer $TOK" -d '{"id":"…","result":{"ok":true}}'
```

| Route | Does |
|---|---|
| `POST /jobs` | add work: a title, a payload, optionally your own id and an `owner` |
| `POST /jobs/list` | everything, with counts per state; filter by `state` and `owner` |
| `POST /jobs/claim` | take exactly one queued job you may take, under a lease |
| `POST /jobs/complete` | finish it, with a result |
| `POST /jobs/fail` | record the error; `retry: true` puts it back |
| `POST /jobs/release` | hand it back without recording a failure |

A claim is a **lease in seconds**. When it runs out the job returns to the
queue, so an agent that dies mid-task costs you a wait instead of a lost job.
Expiry is lazy — it happens the next time anybody touches the store, so there is
no sweeper thread to leak.

Attempts are counted, so a job that keeps failing is visibly `attempts: 3`
rather than cycling quietly for ever.

The queue lives in `.folderhost/jobs.json`. It is a file, not a broker: a list
of jobs does not justify Redis, and a queue you can read with `type` is easier
to reason about when it goes wrong. Finished jobs are kept to 200 and then
trimmed oldest-first.

## 2. Locks that survive a restart

Until this release, `LockTable` was memory only: a restart silently freed every
lease, which is exactly when you least want that — a crashed server coming back
up while two agents still believe they hold `src`.

Locks are now written to `.folderhost/locks.json` and reloaded at startup.
Expired ones are not reloaded; a lease that ran out while the server was down
stays dead.

## 3. Conflicts by content, not by clock

`if_mtime_ns` was a real improvement over `if_mtime`, but both are timestamps,
and timestamps lie: a copy, a checkout, a restored backup, or two machines whose
clocks disagree all produce a version that looks unchanged.

```json
{"path": "src/app.py", "content": "…", "if_sha256": "9f2c…"}
```

`POST /read` now returns the `sha256` of the whole file beside its contents.
Send it back as `if_sha256` and a mismatch is a `409` naming both hashes. An
absent file hashes as empty, so "create this only if nobody else has" needs no
separate flag.

Precedence, when more than one is sent: `if_sha256` first, then `if_mtime_ns`,
then `if_mtime`. Send one.

## 4. One agent cannot take every slot

`FOLDERHOST_MAX_PER_AGENT=1` means a single agent holds at most one `/exec` at a
time, however many slots `FOLDERHOST_MAX_CONCURRENCY` offers. The refusal is
`429` and names the count:

```json
{"detail": "alice already has 1 command(s) running (FOLDERHOST_MAX_PER_AGENT=1)"}
```

`0`, the default, keeps the old behaviour: first come, first served.

## 5. A job can belong to somebody

Until Phase 14 every job was pool work: whoever asked first got it. That is
right for "build the web bundle" and wrong for "review the file Alice just
wrote" — a job addressed to one agent had no way of saying so, and the wrong
agent could claim it, or complete it out from under the right one.

```bash
# addressed work: only alice may take it or close it out
curl -sS $URL/jobs -H "Authorization: Bearer $TOK" \
  -d '{"title":"review app.py","owner":"alice","payload":{"path":"app.py"}}'

# alice is the only one who gets it back; bob's claim skips it
curl -sS $URL/jobs/claim -H "Authorization: Bearer $ALICE" -d '{"lease_s":600}'
```

Three rules, and they are the whole feature:

* **An owner is assigned when the job is added** and never changes. It is a
  promise about who may touch the job, not a note about who picked it up.
* **`claim` skips somebody else's work.** It is a skip, not a refusal: bob
  asking for work gets the next job that is his or nobody's, and an empty
  answer means there is nothing for him — never that alice's queue is blocking
  him.
* **`complete`, `fail` and `release` raise for anybody but the owner**, and the
  message names the owner rather than saying "forbidden".

```json
{"detail": "job 9be9dc64 belongs to alice; bob may not touch it"}
```

A lease that runs out still returns the job to the queue, but it returns it to
**the owner**: alice crashing mid-review costs you a wait, not the job.

### Unchanged: a job with no owner

Leave `owner` out and nothing is different from Phase 7. The job is open to the
first agent that asks, anybody holding the lease can complete or fail it, and
`"owner": ""` in the JSON is the way to spot pool work. Existing queues,
clients and tests keep working — an owner is opt-in.

### Seeing whose work is whose

```bash
curl -sS $URL/jobs/list -H "Authorization: Bearer $TOK" -d '{"state":"queued"}'
curl -sS $URL/jobs/list -H "Authorization: Bearer $ALICE" -d '{"owner":"alice"}'
curl -sS $URL/jobs/list -H "Authorization: Bearer $TOK" -d '{"owner":""}'
```

`owner` filters exactly; `"owner": ""` is the pool, and leaving it out lists
everything. `state` and `owner` combine. Every job in the response carries its
`owner`, so a dashboard can group by it without a second call.

### What ownership is not

It is **not** a permission system. Any token holder can still add a job with any
owner, including somebody else's — the queue is a shared clipboard, not a
authority. What it buys you is that work addressed to an agent stays with that
agent; it does not stop a caller from lying about who the work is for. If you
need that, give each agent its own workspace, or a token whose role cannot
write to the queue at all.

## What this still does not do

- **No push.** Nothing is delivered to an agent that is not asking; `/jobs/claim`
  is a pull. An owned job waits for its owner to ask, which is the point, and
  also the cost.
- **No priorities, no dependencies.** A queue with a `depends_on` field is a
  workflow engine, and this is not one.
- **No fairness between agents.** Claims are oldest-first; a fast agent will take
  more pool work than a slow one. `MAX_PER_AGENT` bounds the damage, not the
  ratio, and ownership only helps the work you addressed to somebody.
- **An owner is not enforced at add time.** Any caller can name any owner. See
  "What ownership is not" above.
- **No reassignment.** A job whose owner has left the team has to be failed and
  added again; there is no `owner` update route, deliberately — it would be a
  way to take somebody else's work.
- **`/spawn` is still default-workspace only.** A process is not yet a workspace
  citizen; that limitation is unchanged from Phase 3.
