# Security model and audit report

`folderhost` runs shell commands on a real machine and is reachable from the
internet through a tunnel. This document says exactly what it protects, what it
does not, and what the last audit found.

Version audited: **1.19.0**. Test suite: **843 tests, 1 skipped** (`pytest -q`),
including a dedicated attack-vector file, `tests/test_security.py`.

---

## 1. Threat model

The attacker we design for:

| Attacker | Assumed capability |
|---|---|
| **A remote AI agent (the intended user)** | Holds the token. Sends any command, any path, any body. May be confused, over-eager, or actively hostile. |
| **A stranger on the internet** | Knows the tunnel hostname, not the token. Can send unlimited requests, spoof headers, brute-force. |
| **Malicious content inside the folder** | A symlink, a weird filename, a 4 GB file, a script that loops. |

Assets: everything outside the jail folder — your SSH keys, browser profile,
other projects, the rest of the disk, and the machine's uptime.

## 2. Two separate promises

This is the part most tools get wrong, so it is stated first.

**Promise A — the API cannot name a path outside the folder.**
Enforced in `folderhost/security.py`. Every path from every route is resolved
(symlinks included) and compared against the root. Violations are `403`.

**Promise B — a shell command cannot touch anything outside the folder.**
This is *only* true with a sandbox:

| Mode | Promise A | Promise B | Where |
|---|---|---|---|
| `FOLDERHOST_SANDBOX=none` (default on Windows/macOS) | yes | **no** | commands run as you, anywhere |
| `FOLDERHOST_SANDBOX=bwrap` (default on Linux when bubblewrap is installed) | yes | yes | folder writable, system read-only, own `/tmp`, own PID namespace |
| Docker image / `docker-compose.yml` | yes | yes | the container is the jail |
| `FOLDERHOST_REQUIRE_SANDBOX=1` | yes | yes or it refuses to start | any |

`FOLDERHOST_SANDBOX=auto` (the default) picks `bwrap` when it is available and
`none` otherwise, and the server prints a warning when it lands on `none`.

Ask the server which one you got, at any time:

```bash
curl -s $URL/selftest -H "Authorization: Bearer $TOKEN" | jq
```

```json
{"sandbox": "bwrap", "confined": true,
 "checks": [{"probe": "read_outside", "confined": true, "detail": "cat ..."},
            {"probe": "write_outside", "confined": true, "detail": "echo pwned > ..."}],
 "note": "Commands are confined to the folder."}
```

The probes drop a canary file in the **host** temp directory, try to read and
write it from inside a command, and let the host decide the verdict — never the
command's exit code. On an unsandboxed server it returns `"confined": false`.
That is the honest answer, not a bug.

## 3. What the audit found

Eight real defects, fixed in 1.1.0, each with a regression test.

### HIGH — `/search` read files outside the jail through a symlink

`Path.rglob("**")` follows symlinked directories. With `linkdir -> /home/you`,
a search returned the contents of `/home/you/...` even though every path went
through the jail check — because the check ran on the path *before* the walk
descended, and the walk then built new paths below the link.

Fix: the walk uses `os.walk(followlinks=False)`, and every candidate file is
re-resolved and re-checked with `is_within(root, resolved)` before a byte is
read. Escapes are counted and reported as `skipped_outside`.
Test: `test_symlink_dir_search_never_reads_outside`.

### MEDIUM — spoofing `CF-Connecting-IP` defeated the brute-force lockout

The throttle keyed on the `CF-Connecting-IP` header, which was trusted from any
peer. Sending a fresh header value on each attempt gave an unlimited supply of
"new" IPs, so the 10-strike lockout never tripped.

Fix: the header is used only when the socket peer is loopback (the cloudflared
case) or `FOLDERHOST_TRUST_PROXY=1` is set. Direct clients cannot pick their
own bucket.
Test: `test_spoofed_client_ip_cannot_dodge_lockout`.

### MEDIUM — a command could hang its request forever after a timeout

After killing the process group, the reader did a blocking `read()` on the
pipes. A grandchild that left the process group (`setsid`) kept the pipe open,
and the request never returned — one leaked request per attempt, and the
concurrency slots stayed taken.

Fix: the post-kill drain is non-blocking with a 500 ms ceiling, then the pipes
are closed.
Test: covered by `test_timeout_is_clamped` / `test_exec_timeout_kills_process`.

### MEDIUM — no request body limit

A `POST /write` with a 2 GB JSON body was parsed into memory before the
`max_file_write` check could reject it.

Fix: an HTTP middleware rejects any `Content-Length` above
`max_file_write * 4/3 + 64 KiB` with `413` before the body is read.
Test: `test_oversized_body_rejected`.

### MEDIUM — Swagger and the OpenAPI schema were public

`/docs` and `/openapi.json` answered without a token, handing an unauthenticated
visitor the full API surface.

Fix: both are off unless `FOLDERHOST_DOCS=1`.
Test: `test_docs_disabled_by_default`.

### LOW — TOCTOU between the jail check and the file open

The path was validated, then opened. A process inside the folder could swap the
file for a symlink in between.

Fix: `O_NOFOLLOW` on the final component for reads and writes (`security.py`),
which is safe here because the resolved path contains no symlinks by then.
Residual: a swapped *intermediate* directory is still possible without a real
sandbox — see §5.

### LOW — `/delete` on a symlinked directory

The path was resolved first, so deleting `linkdir` aimed at the target. A
symlink pointing outside was refused (safe, but you could not remove the link).

Fix: a symlink is unlinked as a link when its own parent is inside the jail,
whatever it points at. The target is never touched.
Test: `test_symlink_delete_removes_link_not_target`.

### LOW — smaller items, all fixed

| Issue | Fix |
|---|---|
| `env` could override `HOME`, `TMPDIR`, `PWD` | reserved names rejected with `400` (`test_env_cannot_override_jail_vars`) |
| Windows killed only the shell, leaving children | `taskkill /F /T` (`executor._kill`) |
| Audit log grew without limit | rotates to `.1` past `FOLDERHOST_AUDIT_MAX_BYTES` |
| `/move` could move a folder into itself; `dst == src` | both rejected |
| `/write` to a directory raised `500` | now `400` |
| `/read` on a directory raised `500` | now `400` |
| `/list` and `/search` could walk forever | file caps and a wall-clock budget, `truncated: true` |
| `Authorization: Bearer` (no value) was treated as a token | now `401` |
| Concurrency cap checked with `Semaphore.locked()` (racy) | exact counter under a lock |
| Symlinked directory listed but entered? | `os.walk(followlinks=False)`; listed, never entered |

## 4. Attack vectors that are tested

`tests/test_security.py` runs each of these against a live app instance and a
real temporary tree with a decoy `secret.txt` outside the jail:

- 18 traversal shapes: `..`, `../..`, `sub/../../x`, `....//`, `..%2f`,
  absolute paths, `//etc/passwd`, `C:\Windows\win.ini`, `\\?\C:\...`,
  `~/.ssh/id_rsa`, `.folderhost-tmp/../../x`, and a NUL byte
- symlink to a file outside: read, write, delete, search
- symlink to a directory outside: list, search, `cwd`, delete
- deleting, moving or overwriting the root itself
- 9 bad-token shapes, both auth headers, the lockout, and header spoofing
- oversized body, reserved env vars, empty command, timeout clamping,
  output cap, audit-log content

The write and delete tests assert the strong invariant: a snapshot of every
file outside the jail is byte-identical before and after.

## 5. Residual risks — read these

1. **`sandbox=none` means the terminal is not confined.** A command can read
   your SSH keys, `~/.aws`, `~/.bash_history`, and curl them out. If you expose
   this to the internet, run `bwrap` or Docker. The server says so at startup
   and `/selftest` proves which state you are in.
2. **The bubblewrap profile is not hermetic.** `/etc` is bound read-only (needed
   for DNS and TLS), so `/etc/passwd`, `/etc/hosts` and machine identity are
   visible. Network is shared by default so `pip install` works; set
   `FOLDERHOST_SANDBOX_NET=0` to cut egress — and expect package installs and
   `git fetch` to fail.
3. **`bwrap` execution was not tested in the audit environment** (no bubblewrap
   there). The argv is unit-tested and the failure path is tested; the actual
   confinement is what `/selftest` is for. Run it once after you install it.
4. **A hostile process inside the folder, without a sandbox, can race the API**
   (swap an intermediate directory for a symlink between check and open). The
   API's own path handling is not the weak link — the missing kernel boundary
   is.
5. **The token is a bearer credential.** Anyone who sees it, in a log, a screen
   share or a chat message, has your terminal. Rotate by restarting with a new
   `FOLDERHOST_TOKEN`.
6. **No TLS between cloudflared and the app**, by design: that hop is loopback.
   Never bind `FOLDERHOST_HOST` to a public interface without TLS in front.
7. **A quick tunnel URL is public and unguessable-but-shared.** Anyone with the
   URL still needs the token, but prefer a named tunnel with Cloudflare Access
   for a second lock.
8. **Not multi-tenant.** One token, one folder, one user. There is no per-user
   isolation and no per-command identity.

## 6. Checklist before you open the tunnel

```bash
python -m folderhost token            # 32+ random characters
export FOLDERHOST_REQUIRE_SANDBOX=1   # refuse to run unjailed (Linux + bwrap)
export FOLDERHOST_HOST=127.0.0.1      # only cloudflared talks to it
export FOLDERHOST_AUDIT_LOG=~/box/.folderhost/audit.log
```

- [ ] nothing secret inside the folder (`.ssh`, `.env`, cloud credentials)
- [ ] `curl $URL/selftest` returns `"confined": true`
- [ ] `/docs` returns 404
- [ ] 11 wrong-token requests return 401 then 429
- [ ] you have read `audit.log` at least once

## 7. Audit 2 - a live Windows install (2026-12-13)

Scope: `python -m folderhost up` on Windows, `FOLDERHOST_SANDBOX=none`, reached
over a `*.trycloudflare.com` quick tunnel. Twenty checks were run against the
running server rather than against the test suite: the unauthenticated ones from
`127.0.0.1` on the host, so that no proxy could inject a credential and turn a
"no token" test into a false pass.

### Passed

| Check | Result |
|---|---|
| `/exec` with no token | `401` |
| `/exec` with a wrong token | `401` |
| Brute force, repeated bad tokens | `401` x9, then `429` for the lockout window |
| Token comparison | `hmac.compare_digest` (constant time) |
| `/read` with `../../../Windows/win.ini` | `403 path is outside the jail` |
| `/read` with an absolute host path | `403` |
| Path containing a NUL byte | `403` |
| `/exec` with `cwd: ".."` and `cwd: "C:\\Windows"` | `403` |
| `/exec` with `env: {"HOME": ...}` | `400 managed by folderhost` |
| `/docs`, `/openapi.json` | `404` |
| `OPTIONS` with a foreign `Origin` | `405`, no `Access-Control-Allow-Origin` |
| `GET /exec` | `405` |
| Oversized body | rejected before parsing (`413`) |
| `CF-Connecting-IP` trust | loopback peer only, unless `FOLDERHOST_TRUST_PROXY=1` |

### Fixed in 1.2.0

**LOW - no security headers.** Every response now carries
`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: no-referrer`, a `default-src 'none'` CSP,
`Cross-Origin-Resource-Policy`, `Cross-Origin-Opener-Policy` and
`Cache-Control: no-store`, plus `Strict-Transport-Security` when the request
arrived over https. Disable with `FOLDERHOST_SECURITY_HEADERS=0`.

**LOW - `GET /` fingerprinted the build.** The unauthenticated index returned
`{"version": "1.1.0"}`, which tells a stranger which CVEs to try. The version is
now only available behind the token, at `/info`.

**MEDIUM - the `.folderhost` state folder was served by the file API.**
`FOLDERHOST_AUDIT_LOG` defaults to `<root>/.folderhost/audit.log`, so the API
could read its own audit trail - and anything else an operator keeps there,
including a handover note with the token. `/read`, `/write`, `/mkdir`, `/move`,
`/delete` and `/exec` `cwd` now return `403` for that directory, and `/list` and
`/search` skip it. Shell commands still reach it: the jail guards paths, not
processes.

**LOW - no address allowlist.** `FOLDERHOST_ALLOW_IPS` takes exact addresses or
CIDR blocks, comma or space separated, and is checked after `CF-Connecting-IP`
resolution. Empty (the default) keeps the old behaviour.

**MEDIUM - `/exec` was unusable for networked commands on Windows.** The
environment whitelist dropped `SystemRoot`, which Winsock needs to load its
service provider, so `pip install`, `git clone`, `curl` and anything using
Python sockets died with `WinError 10106: The requested service provider could
not be loaded or initialized`. `SystemRoot`, `windir`, `SystemDrive`,
`ComSpec`, `PATHEXT`, `APPDATA`, `LOCALAPPDATA`, `USERPROFILE`, `ProgramFiles`
and the other Windows essentials are now passed through. `HOME` is still forced
to the jail.

### Not fixable in code

`FOLDERHOST_SANDBOX=none` on Windows means a command can read
`C:\\Windows\\win.ini` and your whole user profile - confirmed on this install
with `type C:\\Windows\\win.ini`. The API is jailed; the shell is not. On Windows
the only real jail is the Docker image (WSL2 backend) or a separate VM. Until
then, treat the token as root on that machine, and run `/selftest` to see the
truth rather than the promise.


## 8. Long-running processes (1.3.0)

`/exec` waits for its command and kills the tree afterwards, so a dev server
cannot survive it. `POST /spawn` starts a command detached, `POST /processes`
lists it, `POST /kill` stops it and `POST /logs` reads its output. That
capability is a deliberate widening of the blast radius, and the defaults
reflect it.

### What is enforced

- **Off by default.** `FOLDERHOST_ALLOW_SPAWN=0` unless the operator sets it.
  Every other route stays available, so a process started while spawning was on
  can still be listed, read and killed after it is turned off.
- **A lifetime.** `FOLDERHOST_SPAWN_TTL=3600`; a reaper stops anything older and
  marks it `expired`. A process cannot outlive the hour without a new `/spawn`.
- **A cap.** `FOLDERHOST_MAX_PROCESSES=5`, reserved under a lock so concurrent
  calls cannot all pass the check. This counts spawns, not their children - a
  single spawn that forks 500 processes is still one entry. It is a guard
  against a looping agent, not a security boundary.
- **A bounded log.** Output goes through a pipe the server drains into
  `.folderhost/logs/<id>.log`, opened `O_CREAT|O_EXCL` with mode `0600`, and
  writing stops at `FOLDERHOST_SPAWN_LOG_BYTES`. Surplus output is read and
  discarded, so the child never blocks and the disk never fills. A pre-planted
  symlink at a log path makes the open fail rather than write through it.
- **The same jail for `cwd`** as `/exec`, the same environment rules (`HOME` and
  `TMPDIR` inside the jail, fixed whitelist, reserved names refused), and empty
  stdin.
- **Killed on shutdown**, and the log is inside `.folderhost`, which the file
  API still refuses with `403` - `/logs` is the only way to read it.
- **Kill only while tracked as running.** `/kill` refuses to signal a PID the
  registry already sees as exited, which closes the ordinary PID-reuse window.

### Residual risks - read these

1. **A spawned process is never sandboxed**, not even with `FOLDERHOST_SANDBOX=bwrap`
   or inside a Linux host that has bubblewrap installed: it is started directly,
   not through `bwrap`. With the Docker image the container is still the jail.
2. **Orphans after a crash.** The registry is in memory and the child is
   detached, so `kill -9` on the server, a power cut or a panic leaves it
   running with no id to kill through the API. Clean shutdown kills it; nothing
   else does.
3. **`setsid` grandchildren escape `/kill`.** POSIX kills the process group;
   a child that creates its own session survives it. Windows `taskkill /T`
   follows the tree, so this is a POSIX-only gap.
4. **`force: false` is a no-op on Windows.** The child has no console of its
   own to send CTRL_BREAK to, so Windows is always a taskkill. POSIX sends
   SIGTERM, waits five seconds, then SIGKILL.
5. **A spawned process shares the server's console.** `DETACHED_PROCESS` would
   separate it, but on Windows 11 a detached child's redirected stdout never
   reaches the log pipe, which made `/logs` silently useless. The trade is
   deliberate: closing the server's terminal window can take the child with it.
6. **The log is agent-writable.** It lives inside the jail, so a caller with the
   token can read, truncate or delete it through the file API. It is not an
   audit trail; `FOLDERHOST_AUDIT_LOG` is.
7. **The folder can be held open.** A process whose `cwd` is the root, or that
   holds a handle inside it, can block moving or deleting the folder on Windows.
8. **A process that binds a port is reachable on that port**, bypassing the
   tunnel and the token entirely. Bind to `127.0.0.1` inside the jail, not
   `0.0.0.0`.

### Not implemented, and why

Job objects with `KILL_ON_JOB_CLOSE` (Windows) and cgroup v2 `pids.max`
(Linux) would bound descendants at the kernel and survive a crash. Both need
platform-specific plumbing that the test suite here cannot exercise, so they are
recorded as the next step rather than shipped untested.


## 9. Approvals and the widget (1.4.0)

The token is one secret standing between the internet and a shell on the
machine. A token holder who is an over-eager agent is exactly the attacker the
path jail exists for, so the two routes that do lasting damage - `/spawn` and
`/delete` - can be made to wait for a human click.

### What it protects

- **A person is in the loop** for the routes that start something persistent or
  remove something. `/exec` is unchanged: gating every command would make the
  tool unusable.
- **Deny patterns** refuse a command before it is ever offered, so a known-bad
  pattern cannot be clicked through by mistake.
- **Allow patterns** keep the prompt out of the way for the commands you run all
  day.
- **Approval addresses.** With `FOLDERHOST_APPROVAL_IPS` set, only those
  addresses can press Allow or Deny, so a leaked token alone cannot approve its
  own request.

### What it does not protect

1. **`/exec` is not gated by default**, and `exec` is in `FOLDERHOST_APPROVE_ROUTES`
   only if you put it there. A token holder can still run anything one command
   at a time.
2. **The widget is served without a token.** `GET /ui` returns one static HTML
   file; the page asks for the token and keeps it in `localStorage`. Anyone who
   can reach `/ui` can load the page, but cannot read approvals without the
   token.
3. **Approvals are off unless `FOLDERHOST_APPROVALS=1`.** That is deliberate -
   an upgrade must not start blocking scripts - but it means a `.env` copied
   from an older install has no gate at all.
4. **A timeout with `FOLDERHOST_APPROVAL_DEFAULT=allow`** runs the request. The
   default is `deny`; changing it hands the decision back to the clock.
5. **Regexes are matched against the command line only.** A command that reads
   its real payload from a file, an environment variable or the network will not
   look like what it does.


## 10. Several agents on one folder (1.5.0)

One token meant every agent was indistinguishable in the audit log, and a write
could silently discard another agent's work.

- **Named tokens** (`FOLDERHOST_TOKENS`) give each agent an identity; the audit
  log, the approvals list and the process list all name it.
- **Advisory locks** (`/lock`, `/unlock`, `/locks`) stop two agents building the
  same tree. They are advisory on purpose: a determined caller can ignore a
  lock, because a lock is not a sandbox. It is a signal an agent can see.
- **`if_mtime` on `/write`** turns a lost update into a `409`.

Residual: a lock protects nothing from a caller who never asks; it only stops
cooperative ones. `423` is the same for "held by another agent" and "held by a
lease you forgot", so the detail line names the holder and the remaining time.


Found something? Open an issue at
<https://github.com/chaudharyvivek1/folderhost/issues> with a reproduction.
