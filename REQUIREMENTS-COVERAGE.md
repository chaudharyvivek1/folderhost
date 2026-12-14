# Requirements coverage

Every original phase requirement, against what actually shipped at 1.17.0.
Nothing here is marked complete unless there is a route, a file and a test.

Legend: **I** implemented · **P** partially implemented · **M** missing ·
**D** intentionally deferred · **V** independently verified

## Phase 1 — Security hardening

| Requirement | Status | Where |
|---|---|---|
| Security headers, no version on `GET /` | I | `api.py`, `tests/test_security.py` |
| IP allowlist | I | `FOLDERHOST_ALLOW_IPS` |
| Path jail, symlink escape refused | I | `folderhost/security.py` |
| `.folderhost` never served | I | `PROTECTED_DIRS` |
| Roles: viewer/developer/operator/owner | I | `folderhost/auth.py` |
| A request cannot approve itself | I | `approvals.py`, tested |
| Audit log with redaction | I | `folderhost/redact.py` |
| Token TTL and `/revoke` | I | `auth.py`, `/tokens` |
| **Windows process isolation** | **M** | open since Phase 1; see AUD-06 |

## Phase 2 — Universal AI integration

| Requirement | Status | Where |
|---|---|---|
| MCP over Streamable HTTP | I | `/mcp`, `mcp_http.py` |
| Scoped tokens for MCP clients | I | `oauth.py`, client credentials |
| Tool discovery | I | `tools/list`, 35 tools |
| Protocol version negotiation | **I** | three versions, negotiated; unknown proposals get the newest |
| Authorization code + PKCE | **I** | `/oauth/authorize`, single-use codes, S256 |
| Cancellation propagation | **I** | disconnect and `notifications/cancelled` both stop the wait |
| Token revocation for MCP | P | `/revoke` exists; no MCP-side revocation endpoint |
| **ChatGPT / Claude / Cursor compatibility** | **M** | AUD-03 — never tested with a real client |
| Native Hub MCP endpoint | **M** | the hub forwards `/mcp` per device; no aggregated endpoint |

## Phase 3 — Workspaces

| Requirement | Status | Where |
|---|---|---|
| Multiple roots, one instance | I | `workspaces.py`, `X-Folderhost-Workspace` |
| Per-workspace permission ceiling | I | `weakest()`, tested both directions |
| Versioned API | I | `/api/v2` mirrors every route |
| Backward compatibility | I | no header means the default root |
| **`/spawn` per workspace** | **P** | default workspace only; documented |

## Phase 4 — Studio

| Requirement | Status | Where |
|---|---|---|
| File tree, editor, conflict handling | I | `assets/studio.html`, `if_mtime_ns` |
| Command runner | I | one-shot, labelled as not a PTY |
| Approvals, processes, trash, audit views | I | five tabs |
| Workspace switcher | I | header select |

## Phase 5 — Hub

| Requirement | Status | Where |
|---|---|---|
| Device registration and pairing | P | one authenticated POST; **no pairing ceremony** |
| Multi-device routing | I | `POST /route` |
| Heartbeat | I | `/devices/list` probes, 5s cache |
| Reconnect after a tunnel change | I | re-register the same id |
| Remote credential revocation | P | remove the device; `/revoke` on the device |
| **Outbound agent connections** | **M** | devices are dialled, not dialling |
| Hardening | **I** | nine of ten findings fixed in 1.18.0; HUB-02 not reproducible and pinned by a test |

## Phase 6 — Developer tools

| Requirement | Status | Where |
|---|---|---|
| Git management | P | status, diff, log, branches, show, pull — no commit, push or checkout |
| Docker / PM2 / systemd | P | read-only (`ps`, `jlist`, `list-units`) |
| Preview ports | I | `ports` |
| Build and deploy jobs | P | `/spawn` and the queue; no first-class job type |
| **Restart actions** | **D** | blocked on the isolation decision |

## Phase 7 — Multi-agent

| Requirement | Status | Where |
|---|---|---|
| Persistent task queue | I | `jobs.py`, `.folderhost/jobs.json` |
| Workspace leases surviving a restart | I | `.folderhost/locks.json` |
| Conflict detection | I | `if_sha256`, `if_mtime_ns`, locks |
| Parallel execution controls | I | `MAX_CONCURRENCY`, `MAX_PER_AGENT` |
| **Per-job ownership** | **I** | a job may be scoped to one identity |

## Phase 8 — Reliability

| Requirement | Status | Where |
|---|---|---|
| Persistent process tracking | I | `reliability.py`, `/orphans` |
| Resource quotas | P | volume floor only; no per-workspace quota |
| Backup and recovery | P | `/backup`; restore is `tar -xzf` by hand |
| Resumable transfers | **I** | `/uploads` with an offset check that refuses to interleave |
| **Load and failure testing** | **I** | `scripts/loadtest.py`, results in `docs/LOAD-TEST.md` |

## Phase 9 — Production platform

| Requirement | Status | Where |
|---|---|---|
| Cross-platform installers | **I** | both, now with `--profile` and an explicit consent step |
| Automatic updates | **D** | no self-updater, by design |
| Team management | P | named tokens with roles; no group object |
| SDK | I | `clients/python/folderhost_client.py` |
| Plugin system | I | declarations only, nothing evaluated |
| Production security assessment | I | `SECURITY.md` §22 |

## What is genuinely not done

1. **Windows process isolation** (AUD-06) — the oldest open item, and the only
   one that changes the security claim rather than describing it.
2. **Real MCP client verification** (AUD-03) — the compatibility claim is
   unproven until a client connects.
3. **Windows process isolation** (AUD-06) — three profiles now exist and the
   installer offers them; whether to create the account is still the operator's
   call, and no automated test can prove a Windows ACL on a Linux runner.
4. **Hub hardening** — closed in 1.18.0 (nine of ten findings fixed, one not
   reproducible).
5. ~~**Windows and macOS test execution** (AUD-07)~~ — **closed** in 1.18.0.
