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
| `POST /jobs` | add work: a title, a payload, optionally your own id |
| `POST /jobs/list` | everything, with counts per state |
| `POST /jobs/claim` | take exactly one queued job, under a lease |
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

## What this still does not do

- **No push.** Nothing is delivered to an agent that is not asking; `/jobs/claim`
  is a pull.
- **No priorities, no dependencies.** A queue with a `depends_on` field is a
  workflow engine, and this is not one.
- **No fairness between agents.** Claims are oldest-first; a fast agent will take
  more work than a slow one. `MAX_PER_AGENT` bounds the damage, not the ratio.
- **`/spawn` is still default-workspace only.** A process is not yet a workspace
  citizen; that limitation is unchanged from Phase 3.
