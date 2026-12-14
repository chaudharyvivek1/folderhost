# API reference

Base URL: `http://127.0.0.1:8787` locally, or your cloudflared hostname.
Auth on every route except `/healthz`:

```
Authorization: Bearer <FOLDERHOST_TOKEN>
# or
X-Folderhost-Token: <FOLDERHOST_TOKEN>
```

All bodies are JSON. All paths are relative to `FOLDERHOST_ROOT`; absolute paths
are accepted only when they resolve inside the root. Anything that escapes
(including through a symlink) returns `403`.

Swagger is off by default. Set `FOLDERHOST_DOCS=1` to serve `/docs` and
`/openapi.json` — an unauthenticated schema is a free map of the API, so it is
opt-in.

---

## `GET /`
No auth. A one-line banner so a human who opens the URL in a browser is not
confused: `{"service":"folderhost","ok":true,"hint":"..."}`. The version is
deliberately absent: an unauthenticated caller should not learn which build to
attack. It is available behind the token at `/info`.

## `GET /healthz`
No auth. `{"ok": true, "service": "folderhost"}` - nothing else, on purpose.

## `GET|POST /info`
```json
{"version":"1.19.0","root":"/home/me/box","host":"my-pc","platform":"Linux 6.8",
 "python":"3.12.3","cpu_count":16,"disk":{"total":...,"free":...,"used":...},
 "sandbox":"none","elevated":false,"isolation_note":"running as a normal user account","isolated":false,"sandbox_network":true,"limits":{"default_timeout":60,"max_timeout":300,
 "max_output_bytes":262144,"max_read_bytes":2097152,"max_concurrency":2},
 "uptime_seconds":42}
```

## `POST /exec`
```json
{"cmd": "pytest -q", "cwd": ".", "timeout": 120, "env": {"FOO": "bar"}}
```
```json
{"exit_code":0,"stdout":"...","stderr":"","duration_ms":1834,
 "timed_out":false,"truncated":false,"cwd":".","sandbox":"none"}
```
* `cmd` runs as `bash -lc "<cmd>"` (or `FOLDERHOST_SHELL`).
* `timeout` is clamped to `FOLDERHOST_MAX_TIMEOUT`; on expiry the whole process
  group is killed and `timed_out` is `true`.
* Output is capped at `FOLDERHOST_MAX_OUTPUT` bytes per stream; beyond that
  `truncated` is `true` and the rest is discarded.
* At most `FOLDERHOST_MAX_CONCURRENCY` commands run at once; extra calls get
  `429`.

## `POST /spawn`
```json
{"cmd": "npm run dev", "cwd": "web", "name": "next-dev", "env": {"NODE_ENV": "development"}}
```
```json
{"id":"4f9a1c07","pid":48123,"name":"next-dev","cmd":"npm run dev","cwd":"web",
 "started_at":1765000000.42,"log":".folderhost/logs/4f9a1c07.log","running":true}
```
* Starts `cmd` detached and returns at once. stdout and stderr go to
  `.folderhost/logs/<id>.log`, never to a pipe; stdin is empty.
* `cwd` is jailed like `/exec` and the environment rules are the same: `env`
  cannot override `HOME`, `TMPDIR`, `TMP`, `TEMP`, `PWD` or `FOLDERHOST`.
* Tracked processes are killed when the server shuts down; the registry is in
  memory, so a restart forgets them.
* `400` empty `cmd`; `403` `cwd` outside the jail or inside `.folderhost`, or
  spawning disabled (`FOLDERHOST_ALLOW_SPAWN=0`); `429` when
  `FOLDERHOST_MAX_PROCESSES` is reached.

## `POST /processes`
```json
{}
```
```json
{"processes":[{"id":"4f9a1c07","pid":48123,"name":"next-dev","cmd":"npm run dev",
 "cwd":"web","started_at":1765000000.42,"running":true,"exit_code":null,
 "log":".folderhost/logs/4f9a1c07.log","age_s":93}],"max":5,"enabled":true}
```
`age_s` is seconds since `started_at`. Works with spawning disabled, so you can
still see and kill what is running.

## `POST /kill`
`{"id": "4f9a1c07", "force": false}` →
`{"id":"4f9a1c07","killed":true,"running":false,"exit_code":0}`
`force: true` terminates at once; the default asks the process to stop first.
`404` for an unknown `id`.

## `POST /logs`
`{"id": "4f9a1c07", "max_bytes": 4096, "tail": true}`
Returns `{"id","content","size","truncated"}`. `tail` returns the most recent
output; `max_bytes` defaults to `FOLDERHOST_SPAWN_LOG_BYTES`. `404` for an
unknown `id`.

## `GET /ui`
No auth: one self-contained HTML page, the floating approval widget. A browser
hitting `/` is redirected here. The page asks for the token once and keeps it in
`localStorage`. Disable with `FOLDERHOST_UI=0` (returns `404`).

## `POST /approvals`
```json
{}
```
```json
{"pending":[{"id":"6a32eda0","route":"spawn","summary":"npm run dev  (cwd .)",
             "ip":"203.0.113.7","created_at":1765000000.0,"age_s":1.5,
             "expires_in_s":119}],
 "rules":{"enabled":true,"approve_routes":["spawn","delete"],"timeout_s":120,
          "default":"deny","allow_cmds":[],"deny_cmds":[],"allowed_ips":[]},
 "roles":{"developer":["exec","process","read","write"],"owner":["approve","delete",
          "exec","process","read","write"],"operator":["delete","exec","process",
          "read","write"],"viewer":["read"]},
 "identities":[{"name":"alice","role":"developer","capabilities":["exec","process",
                "read","write"]}]}
```
`enabled` is the field to trust: a server with approvals switched off still
reports the rules it *would* apply. `roles` and `identities` are names and
capabilities only - a token never leaves the server.

A route the caller's role cannot reach answers `403` with a detail like
`"alice (viewer) cannot write"`.

## `POST /decide`
```json
{"id": "6a32eda0", "allow": true}
```
```json
{"id":"6a32eda0","allow":true,"applied":true}
```
`403` when the caller's address is not in `FOLDERHOST_APPROVAL_IPS`. `applied:
false` means the request had already timed out or been answered.

## `POST /lock`
```json
{"path": "src", "ttl_s": 300, "note": "running tests"}
```
```json
{"path":"src","agent":"alice","note":"running tests","created_at":1765000000.0,
 "expires_in_s":300,"ttl_s":300}
```
A lock on a folder covers everything under it. `423` if another agent holds a
covering lock; the holder can refresh its own. Locks resolve lexically, so a
symlink can be locked without following it.

## `POST /unlock`
```json
{"path": "src"}
```
```json
{"path":"src","released":true}
```
`released: false` means the lock belongs to somebody else, or there was none.

## `POST /locks`
```json
{}
```
```json
{"locks":[{"path":"src","agent":"alice","note":"running tests",
           "created_at":1765000000.0,"expires_in_s":212,"ttl_s":300}],
 "enabled":true,"ttl_s":300,"agent":"bob"}
```

## `POST /uploads` · `/uploads/chunk` · `/uploads/stat` · `/uploads/finish` · `/uploads/abort` · `/uploads/pending`
A resumable upload that cannot interleave with another agent's.

```json
{"path": "build.zip", "size": 1048576, "sha256": "9f2c…"}   → {"upload_id":"…","offset":0}
{"upload_id": "…", "offset": 0, "data": "<base64>"}          → {"received":262144,"complete":false}
{"upload_id": "…"}                                            → {"path":"build.zip","bytes":1048576,"sha256":"9f2c…"}
```

A chunk whose `offset` does not match what is on disk is `409` naming both
numbers; a size or hash mismatch at `finish` leaves the destination untouched.
The file appears at its path exactly once, by `os.replace`, after it verifies.
`/uploads/stat` says how far an interrupted upload got; `/uploads/pending`
lists what a restart left behind. `FOLDERHOST_UPLOADS=0` turns the whole thing
off.

## `POST /audit`
```json
{"lines": 200, "action": "exec"}
```
```json
{"entries":[{"ts":"2026-12-14T10:00:00+0530","action":"exec","ip":"203.0.113.7",
             "agent":"alice","role":"developer","cmd":"npm test","exit_code":1}],
 "enabled":true,"path":"D:/box/.folderhost/audit.log"}
```
The tail of the audit log, newest last. Owner-only: it is the record of what
everybody did, and a command line is not something every role needs. `enabled`
is `false` when `FOLDERHOST_AUDIT_LOG` is unset.

## `GET /studio`
No auth. The dashboard — file tree, editor, command runner, approvals,
processes, trash and audit — as one self-contained page. It asks for the token
itself and keeps it in `localStorage`.

## `POST /workspaces`
```json
{}
```
```json
{"workspaces":[{"id":"app","label":"My app","root":"D:/projects/app",
                "role":"developer","capabilities":["exec","process","read","write"]},
               {"id":"nginx","label":"nginx config","root":"C:/nginx/conf",
                "role":"viewer","capabilities":["read"]}],
 "default":"app","current":"app","skipped":[]}
```
Every route honours `X-Folderhost-Workspace: <id>`; no header means the default.
An unknown id is `400` with the real ids in the detail.

## `POST /mcp`
JSON-RPC 2.0 over Streamable HTTP. One message per POST.
```json
{"jsonrpc":"2.0","id":1,"method":"tools/call",
 "params":{"name":"read_file","arguments":{"path":"src/app.py"}}}
```
```json
{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"{\"path\":\"src/app.py\",…}"}]}}
```
`202` with no body for a notification. `GET /mcp` is `405` with `Allow: POST, DELETE`
— there is no event stream. `DELETE /mcp` is `204`. Full reference:
[docs/MCP.md](MCP.md).

## `POST /oauth/token`
Client credentials only, form-encoded or JSON.
```bash
-d grant_type=client_credentials -d client_id=cursor-agent -d client_secret=…
```
```json
{"access_token":"fh_…","token_type":"Bearer","expires_in":3600,"scope":"developer"}
```
`400 unsupported_grant_type`, `401 invalid_client`, `404` when no clients are
configured.

## `GET /oauth/authorize`
The consent step for clients that cannot use client credentials. Query
parameters: `response_type=code`, `client_id`, `redirect_uri`, `code_challenge`,
`code_challenge_method=S256`, `state`. The request goes to the approval gate —
a human clicks Allow — and the answer is a `302` to the redirect URI with a
single-use `code` that lives 60 seconds. Every failure redirects with
`error`/`error_description` (`invalid_request`, `unsupported_response_type`,
`access_denied`) rather than rendering a JSON error into a browser.

Then exchange it:

```json
{"grant_type":"authorization_code","code":"…","code_verifier":"…",
 "redirect_uri":"https://client.example.com/cb","client_id":"cursor-agent"}
```

A replay, an expired code, a wrong verifier or a mismatched redirect is
`invalid_grant`; the code is burnt on any exchange attempt.

## `GET /.well-known/oauth-authorization-server`
```json
{"issuer":"https://box.example.com","token_endpoint":"https://box.example.com/oauth/token",
 "grant_types_supported":["client_credentials"],"scopes_supported":["developer","operator","owner","viewer"]}
```

## `POST /tokens`
```json
{}
```
```json
{"identities":[{"name":"alice","role":"developer",
                "capabilities":["exec","process","read","write"],
                "issued_at":1765000000.0,"expires_at":1765003600.0,
                "expires_in_s":3540}],
 "revoked":[],"ttl_s":3600,"expires_in_s":3540}
```
Names, roles and capabilities only — a token never leaves the server.

## `POST /revoke`
```json
{"name": "alice"}
```
```json
{"name":"alice","revoked":true,"revoked_now":["alice"]}
```
Kills one token immediately, without a restart. Every other token keeps working.
`404` for a name that does not exist; repeating a revoke is a no-op that still
answers `200`.

## `POST /running`
```json
{}
```
```json
{"running":[{"id":"a1b2c3d4","cmd":"npm run build","cwd":"web","agent":"alice",
             "started_at":1765000000.0,"timeout_s":300,"ip":"203.0.113.7",
             "age_s":42.1}],
 "max_concurrency":2}
```
`/processes` lists spawns; this lists `/exec` calls that are executing right
now. A caller that disconnects has its command cancelled, so the slot is not
held by a request nobody is waiting for.

## `POST /jobs` · `/jobs/list` · `/jobs/claim` · `/jobs/complete` · `/jobs/fail` · `/jobs/release`
A queue that survives a restart, in `.folderhost/jobs.json`.
```json
{"title":"build web","payload":{"dir":"web"}}
{"lease_s":600}
{"id":"…","result":{"ok":true}}
{"id":"…","error":"tests failed","retry":true}
```
A claim is a lease in seconds; when it runs out the job returns to the queue.
`attempts` counts how many times it has been taken. See
[docs/MULTI-AGENT.md](MULTI-AGENT.md).

## `POST /tools` · `POST /tool`
The closed catalogue of developer tools, and a way to run one.
```json
{"name":"git.status"}
{"name":"git.diff","args":{"path":"src/app.py"}}
```
`POST /tools` lists every tool with `kind`, `available` and a `reason` when the
binary is missing. A `mutate` tool needs `exec` **and** the approval gate. See
[docs/TOOLS.md](TOOLS.md).

## `POST /orphans`
```json
{"orphans":[{"id":"9be9dc64","pid":53552,"name":"next-dev","alive":true}],
 "note":"nothing is killed automatically: a reused pid would make that a way to kill an unrelated process"}
```

## `POST /backup` · `/backups` · `/backup/delete`
```json
{"name":"20261214-120243-b86f.tar.gz","bytes":184320,"files":412,"duration_ms":180}
```
A tar.gz of the workspace in `.folderhost/backups/`, skipping `.git`,
`node_modules` and `.folderhost`, pruned to `FOLDERHOST_BACKUP_KEEP`. A copy, not
a backup strategy. See [docs/RELIABILITY.md](RELIABILITY.md).

## `POST /quota`
```json
{"free_bytes":63825068032,"floor_bytes":524288000,"ok":true}
```
`/write`, `/patch` and `/spawn` answer `507` below the floor.

## `POST /read`
```json
{"path": "src/app.py", "offset": 0, "max_bytes": 65536, "encoding": "utf-8"}
```
Returns `{"path","size","offset","truncated","encoding","content"}`.
`encoding: "base64"` for binary files.

## `POST /write`
```json
{"path": "src/new.py", "content": "...", "append": false, "create_dirs": true,
 "encoding": "utf-8"}
```
Returns `{"path","bytes_written","append"}`. Size limit `FOLDERHOST_MAX_FILE_WRITE`.

## `POST /patch`
```json
{"path": "src/app.py", "old": "return a - b", "new": "return a + b", "count": 1}
```
Replaces exact text and refuses to guess. `409` when `old` is absent, or when it
appears more often than `count` allows and `count` is not `0`. Optional
`if_mtime_ns` gives the same optimistic check as `/write`.

```json
{"path":"src/app.py","replacements":1,"bytes_written":31,"mtime_ns":1765000000123456789}
```

## `POST /stat`
```json
{"path": "src/app.py"}
```
```json
{"path":"src/app.py","exists":true,"is_dir":false,"is_file":true,
 "symlink":false,"size":31,"mtime":1765000000,"mtime_ns":1765000000123456789}
```

## `POST /trash`
```json
{}
```
```json
{"entries":[{"id":"20261213-184233-a1b2c3","path":"src","kind":"dir","bytes":18432,
             "files":12,"agent":"alice","deleted_at":1765000000.0,"age_s":42.1}],
 "enabled":true,"bytes":18432}
```

## `POST /restore`
```json
{"id": "20261213-184233-a1b2c3", "overwrite": false}
```
```json
{"id":"20261213-184233-a1b2c3","path":"src","restored":true}
```
`409` when something lives at that path again and `overwrite` is false.

## `POST /purge`
```json
{"id": "20261213-184233-a1b2c3"}
```
or `{"all": true}`. The only irreversible route in the API.

## `POST /history`
```json
{"path": "src/app.py"}
```
```json
{"path":"src/app.py","versions":[{"id":"1765000000123456789","bytes":31,
  "saved_at":1765000000.0,"agent":"alice"}],"enabled":true,"keep":10}
```

## `POST /revert`
```json
{"path": "src/app.py", "id": "1765000000123456789"}
```
```json
{"path":"src/app.py","reverted_to":"1765000000123456789","bytes":31}
```
The revert snapshots what it replaced, so it can itself be reverted.

## `POST /list`
```json
{"path": ".", "depth": 2, "show_hidden": true}
```
```json
{"path":".","count":3,"truncated":false,"entries":[
 {"name":"src","path":"src","type":"dir","size":0,"mtime":1730000000,"symlink":false}]}
```

## `POST /mkdir`
`{"path": "build", "parents": true}` → `{"path","created":true}`

## `POST /move`
`{"src": "a.txt", "dst": "archive/a.txt", "overwrite": false}`

## `POST /delete`
`{"path": "build", "recursive": true}`. The root itself can never be deleted.
Disable the route entirely with `FOLDERHOST_ALLOW_DELETE=0`.

## `GET|POST /selftest`
Runs two probes from inside a command and lets the host judge them:

```json
{"sandbox":"bwrap","confined":true,
 "checks":[{"probe":"read_outside","confined":true,"detail":"cat folderhost-probe-….secret"},
           {"probe":"write_outside","confined":true,"detail":"echo pwned > ….written (exit 1)"}],
 "note":"Commands are confined to the folder."}
```

`confined: false` with `sandbox: "none"` is the honest answer for an
unsandboxed server, not a failure. Use it after every config change.

## `POST /search`
```json
{"pattern": "TODO", "path": ".", "glob": "*.py", "regex": false,
 "ignore_case": true, "max_results": 200}
```
```json
{"pattern":"TODO","count":2,"hits":[{"path":"src/a.py","line":12,"text":"# TODO: fix"}],
 "scanned":812,"skipped_outside":0,"truncated":false}
```

---

## Errors
| Status | Meaning |
|---|---|
| 400 | Bad request / not a directory / not empty |
| 401 | Missing or wrong token |
| 403 | Path outside the jail, inside `.folderhost`, delete disabled, spawning disabled, or address not in `FOLDERHOST_ALLOW_IPS` |
| 404 | Path does not exist |
| 409 | Destination exists, a stale `if_mtime` / `if_mtime_ns`, or a `/patch` that matched nothing or matched too often |
| 413 | Content too large (also returned before parsing, for an oversized `Content-Length`) |
| 429 | Too many failed tokens, server busy, or the spawn cap is reached |
| 423 | Locked by another agent (`/write`, `/patch`, `/delete`, `/move`) |
| 500 | Server-side failure (e.g. bwrap missing) |

Error bodies look like `{"detail": "path is outside the jail: ../secret"}`.
