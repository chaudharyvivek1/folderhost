# Roadmap

Where folderhost is, and what is deliberately not done yet.

Versions are releases, not phases. The phase plan they were executed against is
in [docs/roadmap/](docs/roadmap/), and Phase 0's evidence report is
[docs/AUDIT-1.8.0.md](docs/AUDIT-1.8.0.md).

## Shipped

| Version | What it added |
|---|---|
| 1.7.0 | Undo: `/delete` moves to a trash, `/write` and `/patch` keep the previous version |
| 1.8.0 | Capability roles (`viewer`/`developer`/`operator`/`owner`), a request cannot approve itself, approvals on by default |
| 1.9.0 | Token expiry and `/revoke`, `.folderhost-tmp` protected, audit redaction, cancelled `/exec`, three-platform CI |
| 1.10.0 | MCP over Streamable HTTP, OAuth client credentials |
| 1.11.0 | Named workspaces with a per-root role ceiling, `/api/v2` |
| 1.12.0 | FolderHost Studio — the dashboard at `/studio`, `POST /audit` |
| 1.13.0 | The hub: several devices behind one address |
| 1.14.0 | A closed catalogue of developer tools — git, ports, docker, services |
| 1.15.0 | Job queue, leases that survive a restart, `if_sha256` conflicts |
| 1.16.0 | Process journal, disk floor, backups |
| 1.17.0 | Installers, a Python client, declared plugins, `/info` reporting `elevated` |
| 1.18.0 | Hub hardening: one outbound destination policy, separate hub identities, bounded I/O, and a CI matrix that finally runs |
| 1.19.0 | Phases 12-15: MCP conformance (PKCE, negotiation, cancellation), resumable uploads, deployment profiles, job ownership, a docs gate and a measured load test |

Every release kept the previous surface working. `/api/v2` exists so a future
breaking change has somewhere to live, and nothing has needed it yet.

## Next, in the order I would take them

**0. MCP client verification.** No ChatGPT, Claude or Cursor has ever connected
to this. The protocol is implemented and tested, PKCE is there for the clients
that need it, and it is still unproven — that is a claim about clients.

**1. Isolation as an installer option.** The open item since the Phase 1 audit.
`docs/PRODUCTION.md` gives the commands to run folderhost as a dedicated
unprivileged account; an installer that offers to do it — and refuses to start
elevated unless told otherwise — is the change that would let the project claim
more than "careful about paths".

**2. `/spawn` per workspace.** A spawned process is still bound to the default
workspace, because its log lives under that root's `.folderhost`. Phase 3 left
this open on purpose rather than land a process in the wrong folder silently.

**3. Resumable uploads as an endpoint.** The recipe works today (`/write` with
`append`, `/stat` to see how far you got), but an append is not atomic with a
concurrent append, so two agents resuming the same file interleave.

**4. A per-workspace size quota.** Only the volume floor exists. Counting a
workspace on every write costs more than it is worth until somebody needs it.

**5. A second hub transport.** Devices are dialled through their own tunnels.
An outbound connection would remove the need for a public URL on every device,
at the cost of a long-lived socket to supervise.

## Not planned

- **A sandbox written here.** `bwrap` and Docker exist; a bespoke one would be
  worse and would invite the belief that the API is one.
- **Multi-tenancy.** One instance, one operator, one token set. Workspaces
  separate folders, not customers.
- **A self-updater.** A tool that holds a shell and can fetch and execute its own
  updates is a supply-chain risk larger than the convenience.
- **A plugin system that imports code.** Plugins are declarations — a name, an
  argv, a kind. Nothing is evaluated.

## How a release is judged

1. `python -m pytest -q` is green on Linux, Windows and macOS.
2. `SECURITY.md` gains a section, or says why it does not need one.
3. `CHANGELOG.md` says what changed for somebody upgrading.
4. The README table lists any new route.
5. Backward compatibility holds, or the breaking change is in `/api/v2`.
