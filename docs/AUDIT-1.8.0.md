# Phase 0 — baseline audit

**Report date:** 2026-12-14
**Baseline commit:** `1929613` (`feat: capability-scoped roles, self-approval refused, approvals on by default (1.8.0)`)
**Working tree at audit time:** clean, `main` level with `origin/main`
**Source changes made:** none. This phase is read-only; the only files added are this report and `docs/roadmap/`.

---

## 1. Inventory

| Item | Count / value | Where |
|---|---|---|
| Version | 1.8.0 | `folderhost/config.py:12` |
| HTTP routes | 31 | `folderhost/api.py` |
| Package modules | 11 | `folderhost/*.py` |
| Package lines | 4,610 | `folderhost/*.py` |
| Test lines | 3,554 | `tests/*.py` |
| Tests | 398 passed, 1 skipped | `pytest -q` |
| Settings | 42 environment variables | `folderhost/config.py` |
| Runtime dependencies | 3 — `fastapi`, `uvicorn[standard]`, `pydantic` | `requirements.txt` |
| Transports | REST over HTTP; MCP over stdio (`mcp_server.py`) | repo root |
| CLI commands | `up`, `serve`, `doctor`, `rotate`, `demo`, `page`, `share`, `token`, `check` | `folderhost/__main__.py` |
| Deployment files | `cloudflared-config.yml.example`, `folderhost.service`, `setup.sh`, `start-windows.ps1` | `deploy/` |
| CI | GitHub Actions, **ubuntu-latest only** | `.github/workflows/tests.yml:11` |

Modules: `api`, `auth`, `agents`, `approvals`, `safety`, `processes`, `executor`, `security`, `config`, `launcher`, `doctor`.

## 2. Test run

| Platform | Command | Result |
|---|---|---|
| Linux (this container, Python 3.12) | `python -m pytest -q` | **398 passed, 1 skipped, 0 failed** in 47.2 s |
| Windows | not executed in this audit | last evidence: 212 passed at 1.3.0, on the owner's machine, before 1.4–1.8 landed |
| macOS | never executed | no runner, no CI job |

The single skip is `tests/test_security.py:357` — *bubblewrap not installed*. That test can only pass on a Linux host with `bwrap` present, and CI does not install it.

## 3. Findings

Ranked by what they cost. Every one is reproduced from the code at `1929613`; none is theoretical.

### P0-1 — Windows has no process isolation, by design

`/exec` and `/spawn` run as the logged-in user. `FOLDERHOST_SANDBOX=none` is the only option on Windows and macOS; `bwrap` is Linux-only and the Docker image is not the default path.

**Evidence:** `config.py` resolves `sandbox_resolved` to `"none"` without `bwrap`; `SECURITY.md` §2 states promise B holds only with a sandbox.
**Impact:** every protection in the API — path jail, roles, approvals, trash — sits above a shell that can read and write the whole machine.
**Remediation:** Phase 1 task 3. Run as a separate unprivileged Windows account with ACLs on the box folder, or inside the Docker image. This is the only fix that closes the class.

### P0-2 — Tokens never expire and cannot be revoked individually

`auth.py` resolves a token to an identity; there is no issue time, no expiry, no revocation list. Rotation means editing `.env` and restarting the server, which also drops every live tunnel URL and every spawned process.

**Evidence:** no `expire`, `revoke` or `rotate` symbol in `folderhost/auth.py`; `launcher.py` writes tokens once into `.env`.
**Impact:** a leaked token is valid until somebody notices and restarts. There is no way to revoke one agent without disconnecting all of them.
**Remediation:** Phase 1 task 1 — issue time and expiry per token, a revocation endpoint, and rotation that does not require a restart.

### P1-3 — `.folderhost-tmp` is served by the file API

`PROTECTED_DIRS` contains only `.folderhost`, but the executor points `TMPDIR`/`TMP`/`TEMP` at `<root>/.folderhost-tmp` and creates it on every run.

**Evidence:** `folderhost/security.py:25` and `:76`; `folderhost/executor.py:75` and `:132`.
**Reproduction:** `POST /write {"path": ".folderhost-tmp/x", "content": "y"}` returns `200`; `POST /read {"path": ".folderhost-tmp/x"}` returns it. The same request against `.folderhost/...` returns `403`.
**Impact:** internal scratch state is readable and writable through the API by any token with `write`. Not a jail escape, but it is the one directory the design intends to keep private and does not.
**Remediation:** add `".folderhost-tmp"` to `PROTECTED_DIRS`. One line; exec is unaffected because the jail guards the file API, not the shell.

### P1-4 — CI cannot catch the bugs this project actually has

`.github/workflows/tests.yml` runs `ubuntu-latest` only.

**Evidence:** `.github/workflows/tests.yml:11`.
**Impact:** every defect found by using the tool in the last week was Windows-only — `WinError 10106` from a stripped environment, `DETACHED_PROCESS` producing a silent empty spawn log, `communicate()` hanging after a timeout. None of them can fail on Ubuntu. The suite was green through all three.
**Remediation:** a matrix of `ubuntu-latest`, `windows-latest`, `macos-latest`, with the bubblewrap test skipped where it cannot run.

### P1-5 — An abandoned `/exec` holds its concurrency slot

`max_concurrency` is 2. A client that gives up does not cancel the command: the server keeps waiting for the worker thread, and the slot stays taken until the command ends or its timeout expires.

**Evidence:** `api.py` `/exec` — the slot is taken before `asyncio.to_thread` and released in `finally`; there is no disconnect handling and no registry of in-flight commands.
**Reproduction:** start two long commands through the API, drop both connections. Every subsequent request returns `429 {"detail":"Server is busy (2 commands already running)."}` for as long as the commands run — observed for over two minutes on the owner's machine.
**Impact:** one careless agent takes the API away from every other agent, with no way to see or stop what is running. `/processes` only tracks `/spawn`.
**Remediation:** cancel on disconnect, and expose in-flight `/exec` calls so they can be listed and stopped.

### P1-6 — The audit log records commands verbatim

`audit.log(..., cmd=body.cmd[:500])` writes the first 500 characters of every command to disk unmodified.

**Evidence:** `folderhost/api.py:511`.
**Impact:** `curl -H "Authorization: Bearer …"`, `psql "postgres://user:pass@…"`, `docker login -p …` — all land in a plain-text file, in clear, forever. The audit log is the one artefact that outlives the session.
**Remediation:** Phase 1 task 4 — redact on a pattern list (bearer tokens, `-p`/`--password`, URLs with credentials) before writing.

### P2-7 — The spawn log's fallback open is not symlink-safe

The first open uses `O_CREAT|O_EXCL|O_NOFOLLOW`; if that fails, the fallback uses `O_TRUNC` **without** `O_NOFOLLOW`.

**Evidence:** `folderhost/processes.py:216`.
**Impact:** mitigated by unpredictable 8-hex ids — an attacker must guess the name and win a race — but the fallback is the weak branch and it exists for a reason nobody documented.
**Remediation:** add `O_NOFOLLOW` to the fallback, or fail the spawn instead of falling back.

### P2-8 — Trash and history are not a backup

Both live under `.folderhost` on the same disk, under the same user. `/purge` removes them; a shell can delete them; a disk failure takes them.

**Evidence:** `folderhost/safety.py`; documented in `SECURITY.md` §12.
**Impact:** undo survives a mistake, not a disaster or a determined agent.
**Remediation:** Phase 8 (backup and recovery). Until then the documentation is the mitigation.

### P2-9 — In-memory registries are lost on a hard crash

The process registry, the lock table, the approval queue and the trash index are all process memory. A clean shutdown kills tracked processes; `kill -9` orphans them with no id to kill through the API.

**Evidence:** `processes.py`, `agents.py`, `approvals.py` — all plain dicts.
**Impact:** an orphan is unkillable through the API and invisible in the widget.
**Remediation:** Phase 8 (persistent process tracking).

### P2-10 — `/search` has no default exclusions

A walk from `.` descends into `node_modules` and `.git`, burns the 15-second budget and returns nothing useful.

**Evidence:** `api.py` `/search` — `os.walk` over the requested base, no default ignore list.
**Reproduction:** on a 1,500-file Node project, `POST /search {"pattern":"getContext","path":"."}` returned `scanned: 0` after exhausting the budget.
**Remediation:** skip `node_modules`, `.git`, `dist`, `build`, `__pycache__` unless the caller asks for them.

### P2-11 — The quick tunnel URL changes on every restart

`cloudflared tunnel --url` is anonymous by design. A stable hostname needs a named tunnel and a domain.

**Evidence:** `launcher.py` `TUNNEL_URL` regex; `FOLDERHOST_PUBLIC_URL` exists for an operator-supplied named tunnel.
**Impact:** every restart invalidates every saved client configuration.
**Remediation:** documentation today; Phase 5 (Hub) or a named-tunnel quickstart.

### P2-12 — Only authentication failures are rate limited

`Throttle` counts failed tokens. A caller with a valid token can call `/exec` as fast as the concurrency cap allows, forever.

**Evidence:** `api.py` `require_token` — `throttle.fail` only on a bad token.
**Impact:** a valid-but-misbehaving agent is bounded only by `max_concurrency` and `max_processes`.
**Remediation:** Phase 8 (resource quotas) or a per-identity request budget.

### P3-13 — `/ui` needs `unsafe-inline`

The widget is one self-contained file, so its CSP allows inline script and style. Every other route stays `default-src 'none'`.

**Evidence:** `api.py` security-headers middleware, the `/ui` branch.
**Impact:** none today; it becomes a finding if the page ever renders untrusted content.
**Remediation:** move the widget to external assets when there is a build step (Phase 4).

### P3-14 — One test never runs in CI

`tests/test_security.py:357` skips without `bwrap`. The sandbox canary is therefore unverified on every platform CI covers.

**Evidence:** the skip line in `pytest -q` output.
**Remediation:** install `bubblewrap` in the Ubuntu job and assert the canary passes there.

## 4. What the audit confirms is sound

- The path jail held under every traversal shape tested — 18 of them, including symlink escapes, NUL bytes, absolute host paths and `..` chains (`tests/test_security.py`).
- No token appears in any response body; `identities()` returns names and capabilities only, and a test asserts the configured token strings are absent.
- Roles are enforced in one place, against one table (`auth.ROUTE_CAPABILITY`), so a new route cannot ship without a capability.
- A request cannot approve itself; the refusal is tested and audited.
- `hmac.compare_digest` is used for both tokens and the approval path, without short-circuiting.
- The output cap keeps the head **and** the tail, so a failed build still shows its error.

## 5. Reconciliation with `docs/roadmap/`

The pack numbers Phase 1 as **1.7.0**. Work already shipped overlaps it:

| Phase 1 task | Status at `1929613` |
|---|---|
| Scoped tokens | **partial** — capability roles shipped in 1.8.0; expiry and revocation do not exist (P0-2) |
| Separate operator approval from agent identity | **done** — a request cannot approve itself |
| Isolation applied to exec and spawn, fail closed | **not started** — P0-1 |
| Protect metadata and secrets; audit redaction, rate limits, atomic ops | **partial** — metadata is protected except `.folderhost-tmp` (P1-3); no redaction (P1-6), no per-route rate limit (P2-12) |

Recommendation: treat Phase 1 as **in progress**, not planned. Finish its four tasks before Phase 2, and renumber the releases so the changelog and the roadmap agree — either adopt the pack's numbering (roles become 1.7.0) or keep the repository's and adjust the pack. Do not run both.

## 6. Proposed Phase 1 scope, if approved

1. Token issue time, expiry and a revocation endpoint that does not need a restart (P0-2).
2. `PROTECTED_DIRS` gains `.folderhost-tmp` (P1-3) — one line.
3. Audit redaction for bearer tokens, passwords and credential-bearing URLs (P1-6).
4. Cancel `/exec` on client disconnect and expose in-flight commands (P1-5).
5. A three-platform CI matrix (P1-4).
6. A written isolation decision: separate account, Docker, or an explicit "accepted risk" note signed off by the owner (P0-1).

Items 2, 3, 4 and 5 are code and tests inside the current architecture. Item 1 changes the token format and needs a migration note. Item 6 is a decision, not a patch.

## 7. Blockers and open questions

- **Windows verification.** This audit ran on Linux. The repository claims Windows support and its recent defects were all Windows-only; no Windows or macOS run has happened since 1.3.0. Phase 1 acceptance should not be signed off without one.
- **Release numbering.** See §5. The pack and the repository disagree.
- **Isolation is a decision.** Whether folderhost ships an installer that creates an unprivileged account, or documents Docker only, changes Phase 1's shape more than any code in it.

## 8. Completion report

| Field | Value |
|---|---|
| Baseline SHA | `1929613` |
| Final SHA | `1929613` — no source change |
| Files added | `docs/AUDIT-1.8.0.md`, `docs/roadmap/` (12 files from the pack) |
| Tests executed | Linux: 398 passed, 1 skipped. Windows/macOS: not run |
| Security impact | none — read-only |
| Compatibility impact | none — documentation only |
| Rollback | delete the two added paths |
| Next phase | Phase 1, scope in §6, on approval |
