# Phase 11 — verification report

Target 1.18.0. Branch `feature/phase-11`. **Not merged.**

| | |
|---|---|
| Tests | **644 passed, 1 skipped** on Linux; 3 skipped on Windows (platform-specific) |
| CI | **ubuntu-latest, windows-latest, macos-latest — all green**, run 49294199563 |
| Compatibility | no route removed, no request shape changed; every new hub setting has a safe default |
| Rollback | `git revert` the merge commit, or pin the previous tag — the registry file format is unchanged |

The CI line is the one that matters: this is the first green matrix in the
project's history. Every push since the workflow was added had failed on at
least one platform (see AUD-07 below).

## Wave 1 — SSRF and authorization

### HUB-04 — destination validation

- **Reproduction:** `Registry.upsert` accepted `http://169.254.169.254/latest/meta-data/`,
  `http://127.0.0.1:22/` and `http://localhost:8787/read`; the hub would POST to
  any of them with a bearer token.
- **Root cause:** the only check was `url.startswith(("http://", "https://"))`.
- **Fix:** `folderhost/hubnet.py`. `validate()` canonicalises and refuses embedded
  credentials, backslashes, control characters, non-ASCII hosts, unknown schemes,
  ports outside the allowlist, cloud metadata by name *and* by resolved address,
  and loopback / link-local / private / multicast / reserved addresses unless the
  operator opts in. `fetch()` then re-checks the peer address after connecting, so
  a name that resolves to something else between validation and connection is
  caught before a byte is sent.
- **Regression tests:** `tests/test_hub_security.py::test_hub_04_*` (14 cases),
  plus `test_a_persisted_device_is_revalidated_on_load`.
- **Result:** pass on all three platforms.
- **Remaining limitation:** a name can still resolve to a *different approved*
  address; the allowlist is by name, not by pinned IP. Documented.

### HUB-03 — identities and capabilities

- **Reproduction:** one token guarded `/devices`, `/devices/remove` and `/route`
  alike; an agent that could only send requests could also register a device
  pointing anywhere.
- **Root cause:** a single `require_token` dependency.
- **Fix:** `folderhost/hubauth.py`. Identities carry capabilities; `admin`,
  `operator`, `agent` and `observer` roles; a closed `HUB_ROUTE_CAPABILITY` map so
  an unknown device route is refused; an agent token equal to the admin token is
  refused at startup.
- **Regression tests:** `test_hub_03_*` (4), `test_an_unknown_route_is_not_forwardable`,
  plus the negative cases in `tests/test_hub.py`.
- **Result:** pass.
- **Remaining limitation:** device-level and workspace-level permissions still do
  the fine-grained work — the hub only decides what it will forward. That is the
  documented intersection rule, not an oversight.

## Wave 2 — transport and credentials

- **HUB-01** — plain `http://` is refused unless the host is loopback or
  `FOLDERHOST_HUB_ALLOW_PLAINTEXT=1`. Tests: `test_hub_01_*` (3).
- **HUB-08** — registry written `0600` on POSIX, with an explicit `icacls` ACL
  (`/inheritance:r`, user + SYSTEM) on Windows. Tests: `test_hub_08_*` (2).
- **HUB-02** — **not reproduced**; `http.client` is now used directly and follows
  no redirects at all, so the class of defect is removed rather than mitigated.
  Test: `test_hub_02_a_redirect_is_not_followed`, `test_hub_02_the_token_is_not_sent_anywhere_else`.
- Credentials are never in a response (`as_dict(reveal=False)`), never printed at
  startup, and the registry is replaced atomically (`os.replace`).

## Wave 3 — reliability

- **HUB-05** — `asyncio.to_thread` at all three blocking call sites. Test proves
  the probe runs off the event-loop thread.
- **HUB-06** — `FOLDERHOST_HUB_TIMEOUT` (default 20s, must exceed the device's
  `/exec` allowance); a hub timeout says *the command may still be running there*.
- **HUB-07** — responses capped at `FOLDERHOST_HUB_MAX_RESPONSE` (default 10 MB),
  truncated with a marker. Test reads a 4 MB body against a 1 KB cap.
- **HUB-10** — one `ThreadPoolExecutor(MAX_PROBES=16)` per process, shared by every
  hub instance. Test counts the pool threads at peak.
- Added: per-identity in-flight limit (backpressure), no automatic retry of
  non-idempotent operations (a forward is never retried).

## Wave 4 — configuration

- **HUB-09** — `load_env()` reads `.env` (cwd, then the project) without
  overriding the environment. Precedence: **process environment > `.env` >
  defaults**. Startup prints the files it read and the identity *names* it has;
  never a value. Tests: `test_hub_09_*` (2).

## Cross-platform — AUD-07

The matrix had been **red on every push since it was added**. The failures were
real, not flakes:

| Platform | Cause | Fix |
|---|---|---|
| Windows | fixtures written in text mode → CRLF → 15 exact-content assertions failed | `tests/conftest.py` writes LF on every platform |
| Windows | `python -c "<200 KB expression>"` exits 1 with no output through `cmd.exe` | cap tested directly against `executor._clip`; the end-to-end version is POSIX-only with that reason in the skip |
| Windows | the `netstat` sample line was the `ss` format; an ACL test asserted POSIX-only behaviour | platform-aware sample; `skipif` |
| macOS | a spawned interpreter cannot accept inbound connections on the runner (connection times out, child alive) | launcher tests serve in-process; the end-to-end tests still spawn folderhost |
| Ubuntu | the sandbox assertion asserted the *runner's* capabilities | assert a known sandbox and that `confined` agrees with it |

Skipped tests are reported, not hidden: 1 skipped on Linux (a platform-conditional
installer test), 3 on Windows (POSIX-only end-to-end cap and ACL assertions).

## What is still open

| ID | Status |
|---|---|
| AUD-01 cancellation propagation | open — Phase 12 |
| AUD-02 authorization code + PKCE | open — Phase 12 |
| AUD-03 real MCP client verification | **open — no client has been connected** |
| AUD-04 per-job ownership | open — Phase 14 |
| AUD-05 `/spawn` per workspace | open — Phase 14 |
| AUD-06 Windows process isolation | open — Phase 13, the decision is the operator's |
| AUD-07 cross-platform CI | **closed** — green on three platforms |

## Rollback

1. `git revert -m 1 <merge-commit>` and redeploy — the hub registry format is
   unchanged, so an existing `hub-devices.json` still loads.
2. If a policy refuses a device that used to work, the error names the exact
   setting: `FOLDERHOST_HUB_ALLOW_PRIVATE`, `..._ALLOW_LOOPBACK`,
   `..._ALLOWED_HOSTS`. Nothing is refused without saying why.
3. `FOLDERHOST_HUB_AGENT_TOKEN` is optional; without it the hub behaves as it did
   before for a single admin token.
