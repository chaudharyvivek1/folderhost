# Changelog

Notable changes to `folderhost`, newest first, in
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) form and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Release dates are
not recorded in this repository, so the headings carry none.

## [1.19.1] - Documentation site

### Added
- documentation site in `docs/` — every markdown page rendered to HTML and published
  with GitHub Pages (`node docs/site/build.mjs`)

### Changed
- the release workflow falls back to a `PYPI_API_TOKEN` secret when PyPI trusted
  publishing is not configured

## [1.19.0] - Phases 12 to 15

### Added
- **MCP conformance:** protocol version negotiation (`2024-11-05`, `2025-03-26`,
  `2025-06-18`), authorization-code + PKCE at `/oauth/authorize`, cancellation
  propagation (a client that disconnects stops the wait; `notifications/cancelled`
  is honoured), and permission-filtered `tools/list` and `tools/call`.
- **Resumable uploads:** `/uploads`, `/uploads/chunk`, `/uploads/stat`,
  `/uploads/finish`, `/uploads/abort`, `/uploads/pending`. A chunk whose offset
  disagrees is `409` naming both; a size or hash mismatch leaves the destination
  untouched; the file appears once, by `os.replace`.
- **Deployment profiles:** `personal`, `shared` and `hardened`, with a startup
  refusal listing every unmet requirement, and installers that ask before
  creating an account or changing an ACL.
- **Per-job ownership:** a job may be scoped to an identity; only that identity
  may claim, complete, fail or release it.
- `scripts/check_docs.py` and a `docs` CI job — routes, settings, tool tables,
  versions and doc links must agree with the code, or the build fails.
- `scripts/loadtest.py` and `docs/LOAD-TEST.md` — a measured run, not a claim.

### Changed
- `/info` carries `profile`, describing what isolation is actually in force.
- `oauth` joins the default approval routes: a PKCE consent is a human decision.
- `FOLDERHOST_OAUTH_CODE_TTL`, `FOLDERHOST_OAUTH_REDIRECT_URIS`,
  `FOLDERHOST_MCP_CALL_TIMEOUT`, `FOLDERHOST_MCP_CANCEL_TTL`,
  `FOLDERHOST_PROFILE`, `FOLDERHOST_ALLOW_ELEVATED`, `FOLDERHOST_UPLOADS`,
  `FOLDERHOST_UPLOAD_TTL`.

### Fixed
- `mcp_server.py` announced version 1.7.0 to every MCP client.
- `SECURITY.md` claimed to audit 1.12.0; `docs/API.md` showed 1.7.0 in its
  `/info` example. The new checker exists so this cannot happen again.

## [1.18.0] - Phase 11, hub hardening

### Added
- `folderhost/hubnet.py` — one outbound destination policy: https by default,
  metadata and internal ranges refused, port allowlist, peer address re-checked
  after connecting, no redirects followed, response size cap.
- `folderhost/hubauth.py` — hub identities with capabilities and a closed
  route map; `FOLDERHOST_HUB_AGENT_TOKEN` and `FOLDERHOST_HUB_TOKENS`.
- `POST /identity` on the hub, so a 403 can be explained.
- Per-identity in-flight limit; `FOLDERHOST_HUB_TIMEOUT`,
  `FOLDERHOST_HUB_MAX_RESPONSE`, `FOLDERHOST_HUB_ALLOWED_HOSTS`,
  `FOLDERHOST_HUB_ALLOWED_PORTS` and the four `ALLOW_*` opt-ins.
- `docs/PHASE-11-REPORT.md`.

### Changed
- The hub loads `.env` like the main server, and prints the files it read and the
  identity names it has — never a token.
- Probing runs off the event loop, through one bounded pool per process.
- A device that fails the destination policy is kept and marked `valid: false`
  with the reason, rather than deleted.

### Fixed
- **SSRF:** the hub would POST to any address, including cloud metadata.
- **Credential split:** one token could both administer the fleet and route.
- **Plaintext:** `http://` device URLs were accepted.
- **Windows ACL:** the registry is now given an explicit ACL.
- **Unbounded reads and threads**, and a timeout that fired before the device's.
- **CI:** the three-platform matrix had been failing since it was added; it is
  green as of run 49294199563.

## [1.17.0] - Phase 9, production

### Added
- `deploy/install.sh` and `deploy/install-windows.ps1` — venv, dependencies, a
  `.env` with a fresh token, and a warning when the shell is elevated.
- `clients/python/folderhost_client.py` — a standard-library client for the whole
  API.
- `FOLDERHOST_PLUGINS` — extra tools declared in JSON, with the same fixed-argv
  discipline and the same approval gate.
- `/info` reports `elevated` and an `isolation_note`.
- `docs/PRODUCTION.md` — install, the account boundary, updates, teams, plugins,
  the SDK and a pre-production checklist.

### Changed
- The roadmap's Phase 9 is complete; `SECURITY.md` §22 is the final assessment.

## [1.16.0] - Phase 8, reliability

### Added
- `/orphans` — spawns journalled to `.folderhost/processes.json`, reported after
  a restart with whether the pid is still alive. Nothing is killed automatically.
- `/backup`, `/backups`, `/backup/delete` — a tar.gz of the workspace, pruned to
  `FOLDERHOST_BACKUP_KEEP`.
- `/quota` and `FOLDERHOST_MIN_FREE_MB` — writes and spawns refuse with `507`
  below the floor.
- `folderhost/reliability.py`, `docs/RELIABILITY.md`.

### Changed
- Resumable uploads documented as `/write` with `append` plus `/stat`, rather
  than a second endpoint that would do the same thing.

## [1.15.0] - Phase 7, several agents at once

### Added
- `POST /jobs`, `/jobs/list`, `/jobs/claim`, `/jobs/complete`, `/jobs/fail`,
  `/jobs/release` — a queue persisted to `.folderhost/jobs.json`, with a lease
  per claim that expires and returns the job to the queue.
- `if_sha256` on `/write` and `/patch`; `/read` returns the file's `sha256`.
- `FOLDERHOST_MAX_PER_AGENT` — a per-agent ceiling on concurrent `/exec`.
- `folderhost/jobs.py`, `docs/MULTI-AGENT.md`.

### Changed
- Locks are written to `.folderhost/locks.json` and reloaded at startup, so a
  restart no longer frees every lease.

### Security
- Conflict detection by content survives a copy, a checkout and a clock that
  disagrees, where a timestamp does not.

## [1.14.0] - Phase 6, developer tools

### Added
- `POST /tools` and `POST /tool` — a closed catalogue of ten commands: git
  status, diff, log, branches, show and pull; listening ports; `docker ps`;
  `pm2 jlist`; `systemctl list-units`.
- `folderhost/tools.py`, `docs/TOOLS.md`.

### Changed
- `tool` joins the default `FOLDERHOST_APPROVE_ROUTES`, so `git.pull` waits for a
  click unless the operator removes it.

### Security
- No shell: fixed argv lists, refs checked before git sees them, a timeout per
  tool, and the argv that ran returned with the result.
- Restarting containers, services or PM2 processes is deliberately absent.

## [1.13.0] - Phase 5, the hub

### Added
- `python -m folderhost.hub` — a second process that registers devices, probes
  their health and forwards a request to the one you name.
- `POST /devices`, `/devices/list`, `/devices/remove`, `POST /route`, `GET /hub`
  — the registry, the forwarder and a dashboard.
- `folderhost/hub.py`, `folderhost/assets/hub.html`, `docs/HUB.md`.

### Security
- The device registry is written `0600` with the mode set before the secret, and
  a device token is never returned by any route.
- The hub refuses to start without its own token.

## [1.12.0] - Phase 4, FolderHost Studio

### Added
- `GET /studio` — the dashboard: file tree, editor with conflict handling,
  command runner, processes, approvals, trash and audit, with a workspace
  switcher. One self-contained page, no CDN, no build step.
- `POST /audit` — the tail of the audit log, filterable by action, owner-only.
- `docs/STUDIO.md` — what the dashboard does, and what it deliberately does not.

### Changed
- `/studio` joins `/ui` in the one exception to `default-src 'none'`: the page
  needs inline script and style, and nothing else does.

### Security
- The page keeps the token in `localStorage` and never in a URL; every node is
  built with `textContent`, so a filename cannot become markup.

## [1.11.0] - Phase 3, workspaces

### Added
- Named workspaces: several roots in one instance, selected per request with
  `X-Folderhost-Workspace`. No header means the default, so existing clients are
  untouched. `POST /workspaces` lists what is served and what was skipped.
- A per-workspace role ceiling. The effective role is the lesser of the token's
  and the workspace's, so a `viewer` workspace stays read-only for everyone.
- `/api/v2/...` — the same routes under a version prefix, additive only.
- `folderhost/workspaces.py`, `docs/WORKSPACES.md`, `workspaces.json.example`.

### Changed
- The path jail, the file routes, `/exec`'s working directory, trash, history and
  locks are all per workspace now.
- A broken `workspaces.json` stops the server with a sentence rather than a
  traceback from inside a request.

### Security
- A refusal now names the workspace and the ceiling that produced it.

## [1.10.0] - Phase 2, MCP over HTTP

### Added
- `POST /mcp` — Model Context Protocol over Streamable HTTP, serving the same
  nineteen tools as the stdio bridge from the same table
  (`folderhost/mcp_tools.py`), so the two cannot drift.
- `POST /oauth/token` — client-credentials grant for clients that fetch a token
  instead of being handed one, scoped to the role beside the client secret.
- `GET /.well-known/oauth-authorization-server` — the metadata a client needs to
  find the token endpoint.
- `folderhost/oauth.py`, `folderhost/mcp_http.py`, `docs/MCP.md`.

### Changed
- `folderhost/__init__.py` imports the app lazily, so `folderhost.mcp_tools` can
  be imported by the stdio bridge without FastAPI installed.

### Security
- `/mcp` authenticates with the same token as everything else; a tool call is
  proxied to the route it names, so a role refusal comes from one place.

## [1.9.0] - Phase 1 of the audit

### Added
- `FOLDERHOST_TOKEN_TTL` — a lifetime for every token; an expired one is refused
  until the server restarts.
- `POST /revoke {"name"}` — kill one token immediately, leaving the others
  working. No restart, no new tunnel URL, no interrupted build.
- `POST /tokens` — names, roles, capabilities and time left. Never a token.
- `POST /running` — `/exec` calls executing right now, which `/processes` never
  showed because it only tracks spawns.
- `folderhost/redact.py` — bearer tokens, password and API-key flags,
  credential-bearing URLs and `*_TOKEN=` assignments are replaced with `***`.

### Changed
- `.folderhost-tmp`, the executor's `TMPDIR`, is now in `PROTECTED_DIRS`. It was
  the one internal directory the file API served.
- An `/exec` whose client disconnects is cancelled, releasing its concurrency
  slot instead of holding it for the whole timeout.
- CI runs on `ubuntu-latest`, `windows-latest` and `macos-latest`, with
  bubblewrap installed on Ubuntu so the sandbox canary stops skipping.

### Security
- The audit log redacts secrets before writing. It outlives the session, and it
  was recording `curl -H "Authorization: Bearer …"` verbatim.

## [1.8.0] - unreleased

The security-hardening release: roles, a refusal to self-approve, and defaults
that start closed.

### Added

- A capability-scoped role model: `viewer`, `developer`, `operator` and `owner`,
  each a fixed set of capabilities.
- Every route declares the capability it needs; without it the answer is `403`,
  and the detail names the capability rather than the route.

### Changed

- Approvals are on by default: `FOLDERHOST_APPROVALS` now has to be set to `0`
  to remove the gate. The default approve routes stay `spawn` and `delete`.

### Security

- **A request can no longer approve itself.** An approval created by one agent
  cannot be granted by that same agent, whatever token or address it presents.
- The role model closes the token's all-or-nothing gap: a `viewer` reads and
  lists, and cannot run a command or write a file.
- Secure defaults for an internet-facing install: the address allowlist and the
  sandbox requirement are the starting point, not optional hardening.

## [1.7.0]

Undo. Delete and overwrite both keep a copy, in `.folderhost` where the file API
cannot reach it.

### Added

- `/delete` moves the target into `.folderhost/trash/<id>/` with a manifest
  instead of unlinking it, and a symlink is moved as a link, never followed.
  `/trash` lists, `/restore` puts back, `/purge` is the only real destruction.
- `/history` and `/revert`: the previous contents of every file `/write` or
  `/patch` replaced, up to `FOLDERHOST_HISTORY_KEEP` versions per path. A revert
  snapshots what it replaced, so it is itself undoable.
- `if_mtime` and `if_mtime_ns` on `/write`: a stale write is a `409` instead of
  a silent overwrite.

## [1.6.0]

### Added

- `/patch` replaces exact text: zero matches is a `409` and nothing changes, and
  two or more is a `409` until you pass `count: 0` or more context.
- `/stat` returns size, `mtime` and `mtime_ns` for a path, without its contents.

### Fixed

- Output was truncated at the head, throwing away the part of a failing build
  that says why. Each stream keeps its first half and its last half now, and
  replaces the middle with a byte count.
- On Windows a timeout could hang the request for ever: a grandchild holding the
  pipes open left `communicate()` with no second bound. It is bounded now.

## [1.5.0]

### Added

- Named tokens: `FOLDERHOST_TOKENS=alice:<tok>,bob:<tok>` gives every agent its
  own credential, and `FOLDERHOST_TOKEN` is recorded as `owner`. The audit log
  gains an `agent` field, and the approvals and process lists show it.
- Advisory locks: `/lock`, `/unlock` and `/locks`. A folder lock covers its
  children, expires after `FOLDERHOST_LOCK_TTL`, and makes `/write`, `/patch`,
  `/move`, `/delete` and `/revert` answer `423` for anyone else.

## [1.4.0]

### Added

- The approval gate: `FOLDERHOST_APPROVALS`, `FOLDERHOST_APPROVE_ROUTES`,
  `FOLDERHOST_APPROVAL_TIMEOUT`, `FOLDERHOST_APPROVAL_DEFAULT`,
  `FOLDERHOST_APPROVE_CMDS`, `FOLDERHOST_DENY_CMDS` and
  `FOLDERHOST_APPROVAL_IPS`. A refused request is a `403` naming the rule.
- The widget at `/ui`: a draggable circle with a count of pending requests and
  three tabs - Approvals, Processes, Rules. It loads without a token, because a
  browser cannot send an `Authorization` header for a page.

### Changed

- Approvals ship off by default, so an upgrade never blocks existing scripts.

## [1.3.0]

### Added

- `/spawn` starts a command in its own process group and returns at once, with
  `/processes`, `/kill` and `/logs` to list, stop and read it. Output goes into a
  log capped at `FOLDERHOST_SPAWN_LOG_BYTES`; the surplus is discarded, so the
  child never blocks on a full pipe and the disk never fills.
- `FOLDERHOST_SPAWN_TTL`: a reaper wakes every five seconds and kills anything
  past its lifetime, and tracked processes die with the server. Spawning is off
  unless `FOLDERHOST_ALLOW_SPAWN=1`.
- `/selftest`: two probes that need a file outside the jail, decided by the host
  rather than the command's exit code, so the server can say whether commands
  are actually confined.

## [1.2.0]

### Added

- Baseline security headers: `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, the two cross-origin policies, a `Content-Security-Policy`,
  `Cache-Control: no-store`, and HSTS over https.
- `FOLDERHOST_ALLOW_IPS`, an allowlist of exact addresses or CIDR blocks.

### Changed

- `GET /` no longer fingerprints the build, and `.folderhost` is refused by the
  file API, so the handover notes and audit log cannot come back out via
  `/read`.

### Fixed

- `/exec` was unusable for networked commands on Windows: Winsock needs
  `SystemRoot` to load its service provider, so pip, git, curl and `urllib` all
  died with WinError 10106. A fixed whitelist of Windows variables now passes
  through.

## [1.1.0]

The first audit, and eight defects fixed with a regression test each.

### Fixed

- `/search` read files outside the jail through a symlinked directory, because
  `Path.rglob` follows links and the jail check ran before the walk descended.
  The walk uses `os.walk(followlinks=False)` now and re-checks every candidate.
- Spoofing `CF-Connecting-IP` defeated the lockout (the header is trusted from a
  loopback peer only, unless `FOLDERHOST_TRUST_PROXY=1`), a bare
  `Authorization: Bearer` was accepted as a token, and Swagger was public.
- A command could hang its request for ever after a timeout, and a huge body was
  parsed into memory before any route saw it. The wait is bounded now and an
  oversized `Content-Length` is refused with `413`.
- A TOCTOU window before the open (`O_NOFOLLOW` now), a symlinked directory
  deleted through its link, `env` overriding `HOME`, Windows killing only the
  shell, an audit log that grew without limit, `/move` into itself, a directory
  passed to `/read` raising `500`, unbounded walks, and a racy concurrency cap.

## [1.0.0]

### Added

- A token-protected HTTP API over exactly one folder: `/exec` to run a shell
  command with the folder as its working directory, and the file routes - read,
  write, list, mkdir, move, delete, search - with base64 for binary.
- The path jail: every path from every route is resolved, symlinks included, and
  compared against the root before anything is opened.
- A timeout, an output cap, a sanitised environment and process-group kill on
  `/exec`, plus the JSONL audit log and `/healthz` without a token.
