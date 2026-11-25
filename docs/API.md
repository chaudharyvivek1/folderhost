# API reference

Base URL: `http://127.0.0.1:8787` locally, or your cloudflared hostname.
Auth on every route except `/healthz`:

```
Authorization: Bearer <FOLDERBOX_TOKEN>
# or
X-Folderbox-Token: <FOLDERBOX_TOKEN>
```

All bodies are JSON. All paths are relative to `FOLDERBOX_ROOT`; absolute paths
are accepted only when they resolve inside the root. Anything that escapes
(including through a symlink) returns `403`.

Interactive docs are served at `/docs` (Swagger) and `/openapi.json`.

---

## `GET /healthz`
No auth. `{"ok": true, "service": "folderbox", "version": "1.0.0"}`

## `GET|POST /info`
```json
{"version":"1.0.0","root":"/home/me/box","host":"my-pc","platform":"Linux 6.8",
 "python":"3.12.3","cpu_count":16,"disk":{"total":...,"free":...,"used":...},
 "sandbox":"none","limits":{"default_timeout":60,"max_timeout":300,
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
* `cmd` runs as `bash -lc "<cmd>"` (or `FOLDERBOX_SHELL`).
* `timeout` is clamped to `FOLDERBOX_MAX_TIMEOUT`; on expiry the whole process
  group is killed and `timed_out` is `true`.
* Output is capped at `FOLDERBOX_MAX_OUTPUT` bytes per stream; beyond that
  `truncated` is `true` and the rest is discarded.
* At most `FOLDERBOX_MAX_CONCURRENCY` commands run at once; extra calls get
  `429`.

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
Returns `{"path","bytes_written","append"}`. Size limit `FOLDERBOX_MAX_FILE_WRITE`.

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
Disable the route entirely with `FOLDERBOX_ALLOW_DELETE=0`.

## `POST /search`
```json
{"pattern": "TODO", "path": ".", "glob": "*.py", "regex": false,
 "ignore_case": true, "max_results": 200}
```
```json
{"pattern":"TODO","count":2,"hits":[{"path":"src/a.py","line":12,"text":"# TODO: fix"}]}
```

---

## Errors
| Status | Meaning |
|---|---|
| 400 | Bad request / not a directory / not empty |
| 401 | Missing or wrong token |
| 403 | Path outside the jail, or delete disabled |
| 404 | Path does not exist |
| 409 | Destination exists |
| 413 | Content too large |
| 429 | Too many failed tokens, or server busy |
| 500 | Server-side failure (e.g. bwrap missing) |

Error bodies look like `{"detail": "path is outside the jail: ../secret"}`.
