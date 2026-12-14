# Threat model

`folderhost` runs real commands on a real machine and is meant to be reachable
from the internet through a tunnel. This page says who the attacker is, what
they can do, and what is in the way. It describes 1.7.0 as it sits on disk, and
names where 1.8.0 changes the answer.

Two layers appear in every table below, and they are not the same thing.

- **code** - something this repository does, which a test can prove.
- **OS** - the kernel, bubblewrap, the container, or your user account. Real,
  but only as strong as the mode you run in.

`SECURITY.md` is the audit record: what was found, what was fixed, in which
version. This page is the model behind it.

## The attackers

| Attacker | Holds | Can do |
|---|---|---|
| **A stranger** | the URL, no token | unlimited requests, spoofed headers, brute force |
| **A token holder, over-eager** | URL and a valid token | anything the API allows, by mistake |
| **A hostile agent** | URL and a valid token | anything the API allows, on purpose, plus a shell |

The asset in all three cases is the same: everything outside the folder. SSH
keys, the browser profile, other projects, the rest of the disk, and the
machine's uptime.

## A stranger with the URL but no token

| Attack | Mitigation | Layer | Residual risk |
|---|---|---|---|
| Guess the token | 32 random bytes from `secrets.token_urlsafe`, compared with `hmac.compare_digest` | code | a hand-picked short token is the hole; `config` refuses anything under 12 characters |
| Brute force it | after 10 failures an address is answered `429` for 300 seconds | code | counted per address, in memory: a restart clears it, a spread of addresses spreads the attempts, and the three numbers are not configurable |
| Map the API first | `/docs` and `/openapi.json` are off unless `FOLDERHOST_DOCS=1`; `/` and `/healthz` carry no version, host or paths | code | route names are in the repository anyway |
| Spoof `CF-Connecting-IP` to dodge the lockout | the header is trusted only from a loopback peer, unless `FOLDERHOST_TRUST_PROXY=1` | code | with that flag set and a public bind, anyone can forge it |
| Replay a request seen on the wire | nothing binds a request to a nonce or a timestamp; the token is a bearer credential | code (absence) | a captured request works again until you rotate the token. The tunnel gives you TLS in transit, not freshness |
| Push a huge body | `Content-Length` over the cap is refused with `413` before the body is parsed | code | a request with no length is not counted by that middleware |
| Find a route that skips auth | only `/`, `/healthz` and `/ui` (HTML only) answer without a token | code | the three are a free liveness probe, and `/ui` is a static file |

## A token holder, over-eager

This is the attacker the design spends most of its effort on, because it is the
one that actually happens.

| Attack | Mitigation | Layer | Residual risk |
|---|---|---|---|
| Delete the wrong tree | `/delete` moves into `.folderhost/trash` and `/restore` puts it back | code | `/purge` is final, and the trash shares the disk with the folder |
| Overwrite the wrong file | `history` keeps `FOLDERHOST_HISTORY_KEEP` versions per path; `if_mtime_ns` turns a stale write into a `409` | code | an append is not snapshotted, and history is not a backup |
| Patch the wrong occurrence | `/patch` refuses zero matches, and refuses two or more unless you pass `count: 0` | code | text that appears the expected number of times in the wrong place still applies |
| Run a command that never ends | timeout clamped to `FOLDERHOST_MAX_TIMEOUT`, then the process group is killed | code | a grandchild that calls `setsid` leaves the group |
| Fork-bomb the box | `FOLDERHOST_MAX_CONCURRENCY` for `/exec`, `FOLDERHOST_MAX_PROCESSES` for `/spawn` | code | both count requests or spawns, not descendants |
| Fill the disk with output | `FOLDERHOST_MAX_OUTPUT` bytes per stream, head and tail kept, the middle dropped with a byte count | code | the dropped middle is gone; a build that fails there says so only by the marker |
| Fill the disk with a chatty dev server | the drain stops writing at `FOLDERHOST_SPAWN_LOG_BYTES` and discards the surplus, so the child never blocks and the file never grows | code | the cap is per process, not in total; `FOLDERHOST_MAX_PROCESSES` bounds how many exist |
| Collide with another agent | advisory locks, a folder lock covering its children, a TTL so a crash does not wedge a tree | code | advisory only: `/exec` ignores locks, and so does an agent that does not ask |
| Escape the folder through the API | every path resolved, symlinks followed, `PROTECTED_DIRS` refused, `O_NOFOLLOW` on the final component | code | see the next table - the shell is not the API |

## A confused or hostile agent with a valid token

| Attack | Mitigation | Layer | Residual risk |
|---|---|---|---|
| Path traversal: `..`, `//etc/passwd`, an absolute host path, `C:\Windows\win.ini`, a NUL byte | `resolve_in_root` then `is_within`; 18 shapes are in `tests/test_security.py` | code | none found in the audit |
| Symlink escape: a link inside the folder pointing out | resolved before the check; `os.walk(followlinks=False)` in `/list` and `/search`; `O_NOFOLLOW` on open | code | `O_NOFOLLOW` covers the last component only. With `sandbox=none` a process inside the folder can still swap an intermediate directory between the check and the open |
| Plant a symlink where a spawn log will be written | the log is created with `O_CREAT` and `O_EXCL` under an 8-hex-character random id, so the path cannot be predicted | code | the drain thread's fallback open uses `O_TRUNC` without `O_NOFOLLOW`; a shell already inside `.folderhost/logs` that wins the race can redirect that write |
| Let the shell out of the folder | `FOLDERHOST_SANDBOX=bwrap` or the Docker image; `FOLDERHOST_REQUIRE_SANDBOX=1` makes the code refuse to start without one | OS + code | with `sandbox=none` a command can read `~/.ssh/id_rsa` and send it anywhere. `/selftest` says so plainly |
| Approve its own request | today: any token holder may call `/decide`, and `FOLDERHOST_APPROVAL_IPS` narrows who by address, not by identity | code | the gate is a speed bump against carelessness, not a boundary against intent. 1.8.0 refuses self-approval |
| Outlive the server | the TTL reaper, and a shutdown handler that kills every tracked process | code | a hard crash leaves orphans, because the registry is in memory and nothing on disk knows the PIDs |
| Have a kill hit the wrong process (PID reuse) | the registry only signals a process it still sees running, and signals the process group of that live child | code | none for the tracked child; a `setsid` grandchild is out of reach |
| Learn from the audit log | it records ip, action, path, exit code and `cmd[:500]`, never the token, and rotates once past `FOLDERHOST_AUDIT_MAX_BYTES` | code | it records the command line, which may contain a secret you typed; and if it lives inside the folder, an agent can truncate it |
| Leak the token through logs and screenshots | `doctor` prints its length only; `/` hides the version; the audit log has no token field | code | `.env`, `.folderhost/ai-prompt.md` and the widget's `localStorage` all hold it in clear text |
| Read the spawn log of another agent | it lives at `.folderhost/logs/<id>.log`, which the file API refuses | code | `/logs` serves it to any token holder; the id is the only access control |
| Fill the disk through trash and history | nothing | - | there is no quota on either. They grow until you `/purge` them |
| Be found through a quick tunnel URL | the URL alone is not enough: the token, the allowlist and the gate all still apply | code | a `*.trycloudflare.com` hostname is public and changes on every restart. A named tunnel with Cloudflare Access is the second lock |

## The sentence to keep

**The folder jail binds the API, not the shell.** Every row above marked "code"
describes a promise about what this server will do with a path you send it. None
of them describes a promise about what a command you ask it to run can touch.
That promise exists only in the "OS" rows: bubblewrap, the container, or a
separate machine.

If you remember one thing from this page, remember that one, because it is the
difference between a tool that scopes an agent to a folder and a tool that
confines one to it - and `folderhost` is the first, deliberately, with the
second available if you install the parts that provide it.
