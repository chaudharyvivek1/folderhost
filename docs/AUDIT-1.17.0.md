# Audit — 1.17.0

Read-only verification of the nine shipped phases, and an investigation of ten
reported defects in `folderhost/hub.py`. No code was changed to produce this
report; every claim below is either a line reference or a reproduction that was
run.

| | |
|---|---|
| HEAD audited | `1dcbb90` |
| Version | 1.17.0 (`folderhost/config.py`, `pyproject.toml`, `folderhost/hub.py`, `mcp_server.py` agree) |
| Tests | 600 passed, 1 skipped (`pytest -q`, Linux, Python 3.12) |
| CI | three-platform matrix configured; **only the Linux leg has ever run here** |
| Windows | not executed since 1.3.0 |
| macOS | never executed |

The last two rows matter more than the pass count: 600 green tests on Linux say
nothing about `os.open` modes, `taskkill` parsing or `ctypes` elevation checks.

## Verdict on the ten hub findings

Nine of ten reproduced. One did not, and is reported as not reproduced rather
than quietly dropped.

| ID | Finding | Verdict | Evidence |
|---|---|---|---|
| HUB-01 | Plaintext HTTP device URLs | **Confirmed** | `hub.py:148` accepts `http://`; a device token is then sent in the clear |
| HUB-02 | Authorization leaked through redirects | **Not reproduced** | see below |
| HUB-03 | One token for administration and agent use | **Confirmed** | `hub.py:292`, every route uses the same `require_token` |
| HUB-04 | SSRF / no destination validation | **Confirmed** | `hub.py:148`; `169.254.169.254`, `127.0.0.1:22`, `localhost:8787` all accepted |
| HUB-05 | Blocking network I/O in async handlers | **Confirmed** | `hub.py:314,319,331` call synchronous `urllib` from `async def` |
| HUB-06 | Hub timeout shorter than device timeout | **Confirmed** | hub 20s (`hub.py:170`) vs device `/exec` up to 300s |
| HUB-07 | Unbounded upstream response read | **Confirmed** | `hub.py:244`; an 8,388,608-byte body was held whole |
| HUB-08 | Plaintext storage, no Windows ACL | **Confirmed** | `hub.py:119`; `0o600` is a no-op on Windows |
| HUB-09 | No `.env` loading at hub startup | **Confirmed** | `hub.py:344` reads `os.environ` only |
| HUB-10 | Unbounded health-check threads | **Confirmed** | `hub.py:213`; 122 concurrent threads for 120 devices |

### HUB-01 — plaintext device URLs (High)

`Registry.upsert` validates `url.startswith(("http://", "https://"))` and stops
there. A device registered as `http://vps.example.com` receives its bearer token
in cleartext on every call, over any network in between.

**Fix:** refuse `http://` unless it resolves to loopback, or unless
`FOLDERHOST_HUB_ALLOW_PLAINTEXT=1` is set explicitly. Document that a tunnel
gives you `https://` for free.

### HUB-02 — Authorization through redirects (not reproduced)

Reported as a leak: a device answering `302` forwards the caller's
`Authorization` header to the new location. Reproduced with a loopback device
returning `302 Location: /landed` — the landing request carried
`Authorization: None`.

CPython's `HTTPRedirectHandler` rebuilds the request without the header, so the
defect does not exist in this code path today. **Not fixed, but pinned**: a
regression test should assert that a redirect never carries the device token, so
that a future switch from `urllib` to another client cannot silently
reintroduce it. Severity downgraded to informational.

### HUB-03 — one token for everything (High)

`require_token` guards `/devices`, `/devices/remove` and `/route` alike. An agent
that is given the hub token *only to send requests* can also register a device
pointing anywhere (see HUB-04) and remove every other device. There is no
administrator/operator split, and no per-device scope.

**Fix:** two tokens — `FOLDERHOST_HUB_TOKEN` (admin: register, remove) and
`FOLDERHOST_HUB_AGENT_TOKEN` (route and list only) — or a role on the hub
credential reusing `auth.ROLE_CAPABILITIES`.

### HUB-04 — SSRF (High)

No destination validation. Confirmed accepted: `http://169.254.169.254/latest/meta-data/`
(cloud metadata), `http://127.0.0.1:22/` (local port scan), `http://localhost:8787/read`
(the hub's own API). The hub will POST to any of them with a bearer token.

**Fix:** resolve the host and refuse link-local, loopback (unless
`FOLDERHOST_HUB_ALLOW_LOCAL=1`), multicast and unspecified addresses; refuse
non-standard ports unless configured; re-check after DNS resolution to close the
rebinding window. This is the finding with the largest blast radius.

### HUB-05 — blocking I/O in async handlers (Medium)

`async def list_devices` calls `hub.probe_all()`, which blocks on `urllib` with a
3-second timeout per device; `async def route` blocks up to 20 seconds. One slow
device therefore stalls every concurrent request to the hub — including
`/healthz`.

**Fix:** `await asyncio.to_thread(...)` at each of the three call sites, and a
bounded `ThreadPoolExecutor` for probes (which also fixes HUB-10).

### HUB-06 — timeout mismatch (Medium)

The hub gives up after 20 seconds; a device allows `/exec` up to
`FOLDERHOST_MAX_TIMEOUT` (300 by default). Every legitimate long command fails
at the hub while still running on the device — and the device keeps running it,
so the caller sees a timeout for work that will still happen.

**Fix:** raise the hub default to the device maximum plus a margin, make it
configurable (`FOLDERHOST_HUB_TIMEOUT`), and return a distinct error when the
hub timed out but the device did not.

### HUB-07 — unbounded response read (Medium)

`_decode(response.read())` reads whatever arrives. An 8 MB body was held whole;
a hostile or broken device can exhaust the hub's memory.

**Fix:** read at most `FOLDERHOST_HUB_MAX_RESPONSE` (default 10 MB), truncate
with a marker, and surface `truncated: true` in the response envelope.

### HUB-08 — credential storage (Medium)

The registry holds a working token for every device. On POSIX it is written
`0600` before the secret goes in — correct. On Windows the mode argument is
ignored, so the file inherits the profile's ACL: readable by any local account
that can read `%USERPROFILE%`.

**Fix:** on Windows, apply an explicit ACL (`icacls … /inheritance:r /grant:r
"%USERNAME%:F"`) after writing, or store the registry under a directory already
restricted. Also consider encrypting at rest with DPAPI — out of scope for a
JSON file, but the ACL is not optional.

### HUB-09 — no `.env` loading (Medium)

`python -m folderhost.hub` reads `os.environ` only. Reproduced: with a `.env`
containing `FOLDERHOST_HUB_TOKEN` in the working directory, the process exits
with "set FOLDERHOST_HUB_TOKEN first". The main server loads `.env` through
`folderhost/envfile.py`; the hub does not.

**Fix:** call the same loader before reading any setting, and say in the error
which files were looked at.

### HUB-10 — unbounded probe threads (Low)

`probe_all` starts one thread per device. 120 devices produced 122 concurrent
threads. A hub with 500 devices forks 500 threads per `/devices/list`, and the
list is polled.

**Fix:** a `ThreadPoolExecutor(max_workers=min(16, len(devices)))`, and cache
health for `HEALTH_TTL` (already implemented) so a poll does not re-probe
everything.

## Findings outside `hub.py`

These came up during the same pass and are recorded here rather than fixed,
because Phase 10 is read-only.

| ID | Finding | Severity |
|---|---|---|
| AUD-01 | `POST /mcp` has no cancellation propagation: a client that disconnects leaves the proxied call running | Medium |
| AUD-02 | No OAuth authorization-code + PKCE flow, so clients that require interactive consent cannot connect | Medium (deferred by design) |
| AUD-03 | MCP compatibility with ChatGPT/Claude/Cursor is **unverified** — no real client has been connected | High, for the claim |
| AUD-04 | A job in the queue has no owner; any `exec` token can claim or complete any job | Medium (documented) |
| AUD-05 | `/spawn` is still default-workspace only | Low (documented) |
| AUD-06 | Windows process isolation remains unresolved — the oldest open item in the project | High |
| AUD-07 | The CI matrix has never executed on Windows or macOS | High, for confidence |

## What this audit does not establish

- That the API is safe against a hostile *operator*: it is not, by design.
- That any MCP client works: no client has been connected (AUD-03).
- That the Windows paths behave: none of them have been executed (AUD-07).
