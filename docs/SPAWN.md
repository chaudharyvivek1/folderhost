# Long-running processes

`POST /exec` waits for the command and kills its process tree when the request
ends. That is right for a test run or a build and wrong for anything meant to
keep running: `npm run dev`, `uvicorn`, a file watcher, a queue worker.
Four routes cover that case (added in 1.3.0):

| Route | Does |
|---|---|
| `POST /spawn` | start a command detached, return at once |
| `POST /processes` | list the processes being tracked |
| `POST /kill` | stop one |
| `POST /logs` | read its output |

Auth, the path jail and the environment rules match the rest of the API. A spawned
process is **not** sandboxed, exactly like `/exec`; see [When not to use it](#when-not-to-use-it).

## How it works

- stdout and stderr go to a pipe that folderhost drains into a log file. The
  request returns immediately because nothing waits for the child, and the log
  stops growing at `FOLDERHOST_SPAWN_LOG_BYTES`: the surplus is read and thrown
  away so the child never blocks on a full pipe and the disk never fills.
- stdin is empty. The command cannot read from your terminal.
- The child gets its own process group: `CREATE_NEW_PROCESS_GROUP` on Windows,
  `start_new_session=True` on POSIX. It survives the request that started it,
  and Ctrl+C in the server's console does not reach it. `DETACHED_PROCESS` is
  deliberately not used: a detached process has no console and its redirected
  stdout never reaches the log.
- `cwd` is jailed exactly like `/exec`, and the environment is built by the
  same rules: `HOME` and `TMPDIR` point into the jail, only a fixed whitelist of
  variables is passed through, and caller-supplied `env` cannot override
  `HOME`, `TMPDIR`, `TMP`, `TEMP`, `PWD` or `FOLDERHOST`.
- The log lives at `.folderhost/logs/<id>.log` inside the jail. The file API
  refuses `.folderhost` with `403`, so `/logs` is the only way to read it
  through the API.
- Tracked processes are killed when the server shuts down: a restart stops your
  dev server.

## Worked example: a Next.js dev server

Start it. `cwd` is relative to the jail root.

```bash
curl -sS $URL/spawn -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"cmd":"npm run dev","cwd":"web","name":"next-dev"}'
```

```json
{"id":"4f9a1c07","pid":48123,"name":"next-dev","cmd":"npm run dev","cwd":"web",
 "started_at":1765000000.42,"log":".folderhost/logs/4f9a1c07.log","running":true}
```

Read the log — the server prints its listening address there, not in the response.

```bash
curl -sS $URL/logs -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"id":"4f9a1c07"}'
```

```json
{"id":"4f9a1c07","content":"  ready - started server on 0.0.0.0:3000\n","size":42,"truncated":false}
```

`/processes` lists it with `running: true` and a growing `age_s`. Stop it:

```bash
curl -sS $URL/kill -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"id":"4f9a1c07"}'
```

```json
{"id":"4f9a1c07","killed":true,"running":false,"exit_code":0}
```

## `POST /spawn`

| Field | Type | Default | Notes |
|---|---|---|---|
| `cmd` | string | *required* | run through the shell |
| `cwd` | string | `"."` | jail-relative, jailed like `/exec` |
| `name` | string \| null | `null` | label for you and the agent; when omitted the server derives one from `cmd` |
| `env` | object \| null | `null` | extra variables; reserved names are ignored |

| Field | Type | Meaning |
|---|---|---|
| `id` | string | 8 hex characters, used by the other three routes |
| `pid` | int | process id of the child |
| `name` | string | label for this process |
| `cmd` | string | command as submitted |
| `cwd` | string | jail-relative working directory |
| `started_at` | float | unix seconds |
| `log` | string | `.folderhost/logs/<id>.log`, relative to the jail root |
| `running` | bool | `true` at this point |
| `ttl_s` | int \| null | seconds until the reaper stops it; `null` means no limit |
| `expired` | bool | `true` once the reaper has stopped it for running too long |
| `log_truncated` | bool | `true` once output was dropped at the log cap |

```bash
curl -sS $URL/spawn -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"cmd":"uvicorn app:api --port 8000","cwd":"service","name":"api"}'
```

Errors: `400` empty `cmd`; `403` `cwd` outside the jail or inside `.folderhost`;
`403` when spawning is disabled; `429` when the tracked-process cap is reached.

## `POST /processes`

Body is `{}`.

| Field | Type | Meaning |
|---|---|---|
| `processes` | array | one entry per tracked process |
| `processes[].id`, `.pid`, `.name`, `.cmd`, `.cwd`, `.log` | as in `/spawn` | same fields, same meaning |
| `processes[].started_at` | float | unix seconds |
| `processes[].running` | bool | still running |
| `processes[].exit_code` | int \| null | `null` while running |
| `processes[].age_s` | int | seconds since `started_at` |
| `processes[].ttl_s` | int \| null | lifetime applied to this process |
| `processes[].expired` | bool | stopped by the reaper rather than by `/kill` |
| `processes[].log_truncated` | bool | output was dropped at the log cap |
| `max` | int | value of `FOLDERHOST_MAX_PROCESSES` |
| `enabled` | bool | whether `/spawn` is allowed |
| `ttl_s` | int \| null | default lifetime for new processes |
| `log_bytes` | int | log cap for new processes |

```bash
curl -sS $URL/processes -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{}'
```

```json
{"processes":[{"id":"4f9a1c07","pid":48123,"name":"next-dev","cmd":"npm run dev",
 "cwd":"web","started_at":1765000000.42,"running":true,"exit_code":null,
 "log":".folderhost/logs/4f9a1c07.log","age_s":93,"ttl_s":3600,"expired":false,
 "log_truncated":false}],"max":5,"enabled":true,"ttl_s":3600,"log_bytes":1048576}
```

`/processes` keeps working when `FOLDERHOST_ALLOW_SPAWN=0`, so you can still
see and stop what is already running.

## `POST /kill`

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | string | *required* | id from `/spawn` |
| `force` | bool | `false` | ask the process to stop first; `true` terminates it at once |

Returns `{"id","killed","running","exit_code"}`: `killed` is whether this call
stopped it, `running` is its state after the call, and `exit_code` is `null`
when there is none yet.

```bash
curl -sS $URL/kill -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"id":"4f9a1c07","force":true}'
```

Errors: `404` unknown `id`.

## `POST /logs`

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | string | *required* | id from `/spawn` |
| `max_bytes` | int \| null | `null` | bytes to return; `null` uses `FOLDERHOST_SPAWN_LOG_BYTES` |
| `tail` | bool | `true` | `true` returns the most recent output, `false` the start of the log |

Returns `{"id","content","size","truncated"}`: `content` is the bytes requested,
decoded as text, `size` is the size of the log in bytes, and `truncated` is
`true` when the log is larger than the content returned.

```bash
curl -sS $URL/logs -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"id":"4f9a1c07","max_bytes":4096}'
```

Errors: `404` unknown `id`.

## Configuration

All optional, all read at startup.

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERHOST_ALLOW_SPAWN` | `0` | set `1` to allow `/spawn`; the other three routes work either way |
| `FOLDERHOST_MAX_PROCESSES` | `5` | cap on simultaneously running spawns - a count of spawns, not of their children |
| `FOLDERHOST_SPAWN_TTL` | `3600` | seconds before the reaper stops a process; `0` disables the reaper |
| `FOLDERHOST_SPAWN_LOG_BYTES` | `1048576` | cap on one log file, and on one `/logs` read |

Spawning is **off by default**. A spawned process outlives the request that
started it and is not sandboxed, so it is opt-in: set `FOLDERHOST_ALLOW_SPAWN=1`
in `.env` when you want a dev server to survive between calls.

## Lifetime and limits

- The registry is in memory. After a restart, processes started earlier are
  forgotten; they may still be running as orphans on your machine.
- Shutting the server down kills the tracked processes, so a restart stops your
  dev server. Start it again after the server is back.
- A process that has exited keeps its entry, with `running: false` and its
  `exit_code`, so you can read the log afterwards.
- A process is stopped when it has run longer than `FOLDERHOST_SPAWN_TTL`,
  whatever it is doing, and marked `expired`. An hour is the default; a dev
  server you still need is one `/spawn` call away.
- The log stops growing at `FOLDERHOST_SPAWN_LOG_BYTES`. Read it with
  `max_bytes` and `tail` rather than asking for the whole file each time.
- The process cap counts spawns, not their children, and a child that calls
  `setsid` escapes the group `/kill` signals. Neither cap is a security
  boundary; on Windows and macOS there is no sandbox behind them at all.

## Screenshots and browser automation

A spawned dev server plus a headless browser is the cheapest way to check that a
page actually renders. Chrome, Edge and Chromium all speak the same protocol, so
a browser is usually already present. For a separate Chromium:

```powershell
winget install --id Chromium.Chromium
```

On macOS `brew install --cask chromium`, on Debian/Ubuntu
`sudo apt install chromium`.

Render one page to a PNG:

```json
{"cmd": "\"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe\" --headless=new --disable-gpu --hide-scrollbars --window-size=1200,820 --user-data-dir=\"C:\\Users\\me\\box\\.folderhost\\chrome\" --screenshot=\"C:\\Users\\me\\box\\shot.png\" http://127.0.0.1:3000", "cwd": "."}
```

Give `--screenshot` and `--user-data-dir` **absolute** paths. Chrome resolves
them against its own working directory rather than the request's, so a relative
`--screenshot=shot.png` fails with `Access is denied. (0x5)`.

The command exits when the image is written, so `/exec` is enough; `/spawn` is
for the dev server the page is served from. Read the image back with
`POST /read {"path": "shot.png", "encoding": "base64"}`.

`--user-data-dir` points at `.folderhost/chrome` deliberately: the profile stays
out of the folder listing, and the file API already refuses `.folderhost`, so it
cannot be served by accident.

## When not to use it

- **One-shot commands belong in `/exec`.** `npm install`, `pytest`, `git
  clone`: you want the exit code and the output in the response, not a log file
  to poll.
- **If you want a real jail, use the Docker image.** A spawned process is not
  sandboxed, exactly like `/exec`. With `FOLDERHOST_SANDBOX=none` it has the
  rights of your user account, including everything outside the folder. The
  container is the only boundary that holds for long-running work.
- **Do not use it as a supervisor.** There is no restart policy, no backoff and
  no supervision: if the process dies, nothing brings it back.
