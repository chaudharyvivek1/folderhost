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
{"version":"1.3.0","root":"/home/me/box","host":"my-pc","platform":"Linux 6.8",
 "python":"3.12.3","cpu_count":16,"disk":{"total":...,"free":...,"used":...},
 "sandbox":"none","isolated":false,"sandbox_network":true,"limits":{"default_timeout":60,"max_timeout":300,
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
| 409 | Destination exists |
| 413 | Content too large (also returned before parsing, for an oversized `Content-Length`) |
| 429 | Too many failed tokens, server busy, or the spawn cap is reached |
| 500 | Server-side failure (e.g. bwrap missing) |

Error bodies look like `{"detail": "path is outside the jail: ../secret"}`.
