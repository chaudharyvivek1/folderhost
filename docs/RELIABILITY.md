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

There is no chunked-upload endpoint, because `/write` already has the two
pieces one needs: `append` and `stat`.

```bash
# 1. send the first chunk, creating the file
curl -sS $URL/write -H "Authorization: Bearer $TOK" -d '{"path":"big.bin",
  "content":"<base64 chunk 1>","encoding":"base64"}'

# 2. send the rest by appending
curl -sS $URL/write -H "Authorization: Bearer $TOK" -d '{"path":"big.bin",
  "content":"<base64 chunk 2>","encoding":"base64","append":true}'

# 3. after a dropped connection, ask how far you got
curl -sS $URL/stat -H "Authorization: Bearer $TOK" -d '{"path":"big.bin"}'
{"exists":true,"size":1048576,"mtime_ns":…}
```

Resume by sending the next chunk; the size tells you where you are. If you care
that the result is the file you meant, hash it and compare — the same `sha256`
that `/read` returns.

The honest limit: an append is not atomic with a concurrent append, so two
agents resuming the same file will interleave. Take a `/lock` first.

## What this does not do

- **No per-workspace size quota.** Only the volume floor. Counting a workspace
  on every write costs more than it is worth.
- **No scheduled backups, no off-site copy, no restore endpoint.** Restoring is
  `tar -xzf` by hand, which is the right level of ceremony for something that
  can overwrite a workspace.
- **No automatic orphan cleanup.** See above: a pid is not an identity.
