# Architecture

`folderhost` is one Python process. A FastAPI app serves 29 routes on
`127.0.0.1:8787`, every path is resolved against one folder before anything is
opened, and the commands it starts run as your user. That is the whole design;
the rest of this page is the detail.

## The modules

| Module | Job | Failure it exists to absorb |
|---|---|---|
| `api.py` | the app: 29 routes, the auth dependency, two middleware, the audit log, the throttle | an unauthenticated or oversized request reaching a handler |
| `security.py` | the path jail, the safe open, the token comparison, the IP allowlist | a path that leaves the folder |
| `executor.py` | one command: environment, timeout, head-and-tail output cap, process-group kill, optional bwrap | a command that never ends, floods its output, or leaves children behind |
| `processes.py` | detached spawns, the TTL reaper, the capped log | a dev server holding a request open for ever, or filling the disk |
| `approvals.py` | the click gate | something irreversible happening while nobody was watching |
| `redact.py` | strips bearer tokens, passwords and credential URLs from a command line | the audit log outliving the session with a secret in it |
| `jobs.py` | a queue on disk with leases | work lost when the agent holding it dies |
| `workspaces.py` | several roots, each with a role ceiling | one instance per folder, or a root that can reach its sibling |
| `reliability.py` | process journal, disk floor, backups | orphans after a crash, a full disk, no copy to go back to |
| `tools.py` | a closed catalogue of fixed-argv commands | a second, prettier shell |
| `mcp_tools.py` | the MCP tool table, shared by both transports | two copies of a tool list drifting |
| `mcp_http.py` | MCP over Streamable HTTP | a remote agent needing anything installed locally |
| `oauth.py` | client-credentials tokens | a client that would rather fetch a token than be handed one |
| `hub.py` | a registry of devices, and routing to them | one URL per machine |
| `auth.py` | capabilities, roles, token book | one token that can do everything, and an agent indistinguishable from its operator |
| `agents.py` | advisory locks, and the identity of the request in flight | two agents overwriting each other's work |
| `safety.py` | trash and file history | an agent that deletes or overwrites the wrong thing |
| `config.py` | 42 settings; all but `sandbox_resolved` (derived) come from an environment variable | a setting that is silently wrong instead of fatal |
| `launcher.py` | `up`: `.env`, server, tunnel, handover, live test | a URL and token that were never actually proved to work |
| `doctor.py` | a redacted health report | a failure you cannot describe without leaking the token |

`launcher.py` and `doctor.py` are the command line; the first eight are the
server.

## A request, end to end

```
   AI agent (any HTTP client)
        |   POST /exec   Authorization: Bearer <token>
        v
   cloudflared          outbound tunnel, dials 127.0.0.1:8787
        |
        v
   uvicorn, one process
        |
        +--> reject_oversized_bodies   Content-Length over the cap -> 413, body never parsed
        +--> add_security_headers      nosniff, frame-deny, CSP, no-store, HSTS over https
        |
        +--> require_token             allowlist -> throttle -> TokenBook -> agent name
        |        403 / 429 / 401, before the route body is looked at
        |
        +--> require_approval          only when the route is in FOLDERHOST_APPROVE_ROUTES
        |        403 unless a click, an allow-regex or the default lets it through
        |
        +--> jail(rel)                 resolve_in_root -> is_protected -> Path, or 403
        |
        +--> the handler
                 |
                 +-- file routes      open_read / open_write   (O_NOFOLLOW)
                 +-- /exec            asyncio.to_thread(executor.run, ...)
                 +-- /spawn, /kill    asyncio.to_thread(registry.start | registry.kill)
                 +-- everything else  a short, non-blocking call
```

The order matters. A stranger never reaches the jail check, and a path that
escapes never reaches a handler. Only `/`, `/healthz` and the widget HTML at
`/ui` answer without a token, and none of the three says anything about the
build.

## The two promises

| | Promise | Where it is enforced |
|---|---|---|
| A | the API cannot name a path outside the folder | always, in `security.py` |
| B | a shell command cannot touch anything outside the folder | only with bubblewrap or Docker, or `FOLDERHOST_REQUIRE_SANDBOX=1` to refuse to start without one |

Promise A holds for every route, including the `cwd` on `/exec` and `/spawn`.
Promise B is not a property of this code at all: it is the kernel
or the container. `/selftest` runs two probes that need a file outside the jail
and lets the host decide the verdict, so the server tells the truth about which
one you have. With `sandbox=none` the answer is `"confined": false`, and that is
the honest answer, not a bug.

## Where state lives

Everything the server keeps for itself is under `.folderhost/` in the root:

| Path | Holds |
|---|---|
| `.folderhost/trash/<id>/` | the payload of a deleted file or folder, plus `manifest.json` |
| `.folderhost/history/<name>-<hash>/` | the previous contents of an overwritten file, `*.bak` and `*.json` |
| `.folderhost/logs/<id>.log` | the output of one spawned process, capped at `FOLDERHOST_SPAWN_LOG_BYTES` |
| `.folderhost/audit.log` | the JSONL audit trail, when `FOLDERHOST_AUDIT_LOG` points there |
| `.folderhost/handover.txt`, `.folderhost/ai-prompt.md` | what the launcher writes for you, token included |

`.folderhost` is in `PROTECTED_DIRS`, so every file route refuses it with `403`,
and `/list` and `/search` never descend into it. A caller who already holds the
token still cannot pull the on-disk copy of that token back out through `/read`.

One detail worth knowing rather than discovering: `executor.build_env` sets
`HOME` to the root and `TMPDIR` to `root/.folderhost-tmp`, so a command's temp
files land inside the jail. That directory is *not* protected - the file API
will serve it - which is why it holds nothing but scratch files.

## Concurrency

One process, one event loop, and three rules that keep it responsive.

- **`/exec` is capped, not queued.** `FOLDERHOST_MAX_CONCURRENCY` (2 by default)
  counts commands in flight in an exact integer under an `asyncio.Lock` - a
  `Semaphore` cannot be inspected reliably - and a third caller gets `429`
  immediately. Waiting in a queue would look like a hung request.
- **The spawn cap is reserved under a lock.** `ProcessRegistry.start` takes a
  `threading.RLock`, reaps what has expired, counts what is still running, and
  reserves the slot before `Popen`. Without that, five concurrent calls would
  all pass the check and all spawn.
- **The loop must never block.** `executor.run`, `registry.start` and
  `registry.kill` are all blocking calls - they wait on a process, a pipe or a
  signal - so each is dispatched with `asyncio.to_thread`. Anything else that
  touches the disk is small enough to do inline.

Two daemon threads run beside the loop: one per spawned process drains its pipe
into the log, and one reaper wakes every five seconds to kill anything past
`FOLDERHOST_SPAWN_TTL`. The audit log takes a `threading.Lock` around each
append, so two concurrent requests cannot interleave a line.

## What is deliberately not here

- **No database.** State is files in `.folderhost`, read with `json` and
  `pathlib`. A single user does not need a schema.
- **No queue.** A request that cannot run now is refused, not deferred. There is
  no worker, no retry, no dead-letter.
- **No Redis, no broker, no cache.** The server holds no external dependency
  beyond the Python packages in `requirements.txt`.
- **One process.** No workers, no sharding, no cluster. A second copy is a
  second server on a second port with its own folder and token.
- **In-memory registries that a restart forgets.** The process table, the lock
  table, the pending approvals and the throttle counters all live in RAM. A
  restart clears them, which is why tracked processes are killed on shutdown
  rather than left orphaned and unkillable through the API.
