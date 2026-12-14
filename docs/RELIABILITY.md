# Reliability

What survives a crash, what stops a disk filling up, and how to get a copy of a
workspace.

## Processes across a restart

The spawn registry used to be memory only. A hard crash left processes running
with no id to kill them through the API, and nothing to say they had ever
existed.

Every `/spawn` is now journalled to `.folderhost/processes.json`. After a
restart:

```bash
curl -sS $URL/orphans -H "Authorization: Bearer $TOK" -d '{}'
```

```json
{"orphans":[{"id":"9be9dc64","pid":53552,"name":"next-dev","cmd":"npm run dev",
             "cwd":"web","started_at":1765000000.0,"alive":true}],
 "note":"nothing is killed automatically: a reused pid would make that a way to
         kill an unrelated process"}
```

**Nothing is killed automatically, on purpose.** Between a crash and the
restart, the operating system may have handed that pid to something else;
killing by number would then be a way to stop an unrelated process. The server
reports and you decide — `kill <pid>` from a shell, or `taskkill /PID` on
Windows.

A graceful shutdown still stops every tracked process. The journal is for the
ungraceful case.

## The disk floor

```bash
FOLDERHOST_MIN_FREE_MB=500
```

`/write`, `/patch` and `/spawn` refuse with `507` when the volume has less free
space than that, before anything is created. The floor is on the **volume**, not
the workspace, because a full disk breaks the whole machine and stopping at
"nearly full" is the only useful place to stop.

```bash
curl -sS $URL/quota -H "Authorization: Bearer $TOK" -d '{}'
{"free_bytes":63825068032,"floor_bytes":524288000,"ok":true}
```

## Backups

```bash
curl -sS $URL/backup -H "Authorization: Bearer $TOK" -d '{}'
{"name":"20261214-120243-b86f.tar.gz","bytes":184320,"files":412,"duration_ms":180}
```

A tar.gz of the workspace, written to `.folderhost/backups/` and pruned to
`FOLDERHOST_BACKUP_KEEP` (default 5). It skips what should not be in a backup:
`.folderhost`, `.folderhost-tmp`, `.git`, `node_modules`, `dist`, `build`,
`__pycache__`, `.venv`.

`POST /backups` lists them, `POST /backup/delete {"name"}` removes one, and a
name is always a plain file name — `../../etc/passwd` is refused.

**This is a copy, not a backup strategy.** It lives on the same disk, it runs
when you ask, and nothing schedules it. It is what you take before something
risky. For a real backup, copy these archives somewhere else, or use `git`.

## Resumable uploads

`/write` takes a whole file in one request, which is fine for a source file and
hopeless for a 2 GB archive over a link that drops. Appending with
`"append": true` looked like the fix and is not one: an append is not atomic,
so two senders resuming the same path interleave into a file that is neither of
theirs and nothing tells you it happened.

Phase 14 adds a chunked upload in `folderhost/uploads.py`. It is staged, it is
checked, and it cannot interleave. The routes below are thin wrappers in
`api.py`; every rule in this section is enforced in the module, so the same
behaviour is available to anything that imports it.

```bash
# 1. begin: say what you are sending, and how big it is
curl -sS $URL/uploads -H "Authorization: Bearer $TOK" \
  -d '{"path":"big.bin","size":5242880,"sha256":"9f2c…"}'
{"upload_id":"1f4d9a2c8b7e6035","offset":0,"size":5242880,"path":"big.bin"}

# 2. chunks, each declaring the offset it belongs at
curl -sS $URL/uploads/chunk -H "Authorization: Bearer $TOK" \
  -d '{"upload_id":"1f4d9a2c8b7e6035","offset":0,"data":"<base64>"}'
{"upload_id":"1f4d9a2c8b7e6035","received":1048576,"offset":1048576,
 "size":5242880,"complete":false}

# 3. after a dropped connection, ask where you got to
curl -sS $URL/uploads/stat -H "Authorization: Bearer $TOK" \
  -d '{"upload_id":"1f4d9a2c8b7e6035"}'
{"upload_id":"1f4d9a2c8b7e6035","offset":3145728,"size":5242880,"age_s":42.0}

# 4. finish: verify, then move into place
curl -sS $URL/uploads/finish -H "Authorization: Bearer $TOK" \
  -d '{"upload_id":"1f4d9a2c8b7e6035"}'
{"path":"big.bin","bytes":5242880,"sha256":"9f2c…"}
```

| Route | Body | Does |
|---|---|---|
| `POST /uploads` | `path`, `size?`, `sha256?` | open an upload; nothing is written at `path` |
| `POST /uploads/chunk` | `upload_id`, `offset`, `data` (base64) | append one chunk at `offset` |
| `POST /uploads/stat` | `upload_id` | where it got to |
| `POST /uploads/finish` | `upload_id` | verify size and hash, then `os.replace` |
| `POST /uploads/abort` | `upload_id` | throw the partial file away |
| `POST /uploads/pending` | — | every upload still waiting |

### It cannot interleave

A chunk declares the offset it belongs at. If that is not where the file
currently ends, the chunk is refused and the message carries both numbers:

```json
{"detail": "upload 1f4d9a2c8b7e6035: chunk claims offset 0 but 1048576 bytes are
            already written. Resume from offset 1048576, or abort and start again."}
```

That is the whole defence, and it is enough: two senders racing the same upload
cannot both be right about the offset, and the loser is told to look again
rather than quietly corrupting the file. `offset` is the only ordering the
server trusts, and it is compared against the file on disk, not against a
counter in memory.

### Nothing partial at the destination

Chunks land in `<root>/.folderhost-tmp/uploads/<upload_id>.part`. The
destination path is written exactly once, by `os.replace`, and only after:

* the byte count matches the declared `size` (if one was declared), and
* the `sha256` of the staged file matches the declared hash (if one was
declared).

A mismatch raises and **leaves the destination untouched** — an existing file
at that path keeps its old contents. The staged file is kept, so a short upload
can be topped up and finished again; a wrong hash has to be aborted and resent.

Declaring neither `size` nor `sha256` is allowed and gives you an atomic
replace with no verification. Declare at least the size: it is the cheap half.

### A restart does not lose the work

Upload state is in memory plus a JSON manifest at
`.folderhost-tmp/uploads/manifest.json`. After a restart the manifest is read
back, and the size of each `.part` file is taken as the truth — a crash between
the write and the manifest update leaves the record one chunk behind, and
trusting the file instead of the record is what stops that wedging every later
chunk.

```bash
curl -sS $URL/uploads/pending -H "Authorization: Bearer $TOK" -d '{}'
{"uploads":[{"upload_id":"1f4d9a2c8b7e6035","path":"big.bin","offset":3145728,
             "size":5242880,"age_s":1800.0}]}
```

That is the abandoned-upload report: a sender that died mid-file shows up here
with the offset it reached, and it can resume from it or be aborted.

### Abandoned uploads are pruned

A `.part` file nobody has touched for `FOLDERHOST_UPLOAD_TTL` seconds (default
86400) is deleted the next time the store is touched — no sweeper thread, the
same lazy expiry the queue uses. Aborting deletes immediately.

The temp files live under `.folderhost-tmp`, which `/read` and `/list` already
refuse to serve, so a staged file cannot be pulled back out through the API.
They do count against the volume: the same `FOLDERHOST_MIN_FREE_MB` floor
applies, so a full disk refuses `POST /uploads` before the first chunk rather
than after the last.

### The jail still applies

A destination goes through `folderhost.security.resolve_in_root`, exactly like
`/write`. `../../etc/passwd`, an absolute path outside the root, a symlink
pointing out of it, and a NUL byte are all refused before a temp file is
created. The upload temp area itself is not a legal destination.

### What is still not there

- **No parallel chunks.** One upload is one ordered stream; there is no way to
  send chunks 3 and 4 at the same time. Deliberate: parallel chunks need a
  bitmap and a lock per offset, which is a different and much larger feature.
- **No resume across a changed `size`.** The declaration is made once. Getting
  it wrong means abort and begin again.
- **No per-upload ownership.** An `upload_id` is a bearer token: whoever holds
  it can send chunks to it. Treat it like one.

## What this does not do

- **No per-workspace size quota.** Only the volume floor. Counting a workspace
  on every write costs more than it is worth.
- **No scheduled backups, no off-site copy, no restore endpoint.** Restoring is
  `tar -xzf` by hand, which is the right level of ceremony for something that
  can overwrite a workspace.
- **No automatic orphan cleanup.** See above: a pid is not an identity.
