# Roadmap

`folderhost` today is one process, one folder, one token. This page says where
it is going, in order, and what each release is allowed to assume about the ones
before it. It is a plan, not a promise: a release ships when its checklist is
done and the tests that cover it pass.

Two things worth stating before the list, because they are the assumptions
people get wrong.

- **v1.x keeps one root per instance.** One server, one `FOLDERHOST_ROOT`, one
  jail. If you want a second folder today, run a second instance on a second
  port with its own token. Multiple roots is v1.9.0 and does not exist yet.
- **A version number is not a feature switch.** Everything up to 1.7.0 is in the
  code on disk. Everything from 1.8.0 upwards is not, and nothing below should
  be read as describing behaviour you can call today.

## v1.7.0 - shipped

The release that made mistakes survivable. `/delete` stopped unlinking and
started moving into `.folderhost/trash`, `/write` and `/patch` started keeping
the version they replaced, and `/patch`, `/stat`, advisory locks, the approval
gate and named tokens all landed together. Two agents pointed at one folder can
now tell each other apart in the audit log, lease a path before building it, and
undo each other's worst work.

- [x] Trash: `/delete` moves into `.folderhost/trash/<id>/` with a manifest, and `/restore` puts it back.
- [x] History: the previous contents of an overwritten file, listed by `/history`, restored by `/revert`.
- [x] `/patch` and `/stat`, with `if_mtime` and `if_mtime_ns` on `/write` so a stale write is a `409`.
- [x] Named tokens (`FOLDERHOST_TOKENS`) and advisory locks (`/lock`, `/unlock`, `/locks`).
- [x] The approval gate and the widget at `/ui`.

## v1.8.0 - in progress

The security-hardening release. Right now the token is one credential and every
capability at once: whoever holds it can run a command, write a file, and
approve the very request that asked for permission. 1.8.0 splits that into
roles, refuses a request that tries to approve itself, and turns the safer
option on by default so a fresh install starts closed rather than open.

- [ ] Four roles - `viewer`, `developer`, `operator`, `owner` - each a fixed set of capabilities.
- [ ] Every route declares the capability it needs, and a request without it is refused with `403`.
- [ ] An approval can never be granted by the request that created it.
- [ ] Approvals on by default, with a documented migration for installs that already rely on them being off.
- [ ] Secure defaults for an internet-facing install: sandbox required where the platform allows it, and the address allowlist set.

## v1.9.0

More than one folder. One root per instance is the limit you hit the moment an
agent needs to touch two projects, and the workaround - two instances, two
ports, two tokens - is worse than the problem. v1.9.0 gives the process several
roots, each jailed on its own, with every request naming the one it means, and
puts a version in the URL so a client can say which contract it is written
against.

- [ ] Multiple workspace roots per instance, each resolved and jailed separately.
- [ ] Device and workspace targeting on every request, so a client names what it is acting on.
- [ ] Per-workspace permissions and limits: timeouts, output caps, write sizes, allowed routes.
- [ ] A versioned REST surface, with the current paths kept as aliases for one release.
- [ ] Backward-compatibility tests that replay every 1.x request shape against the new surface.

## v2.0.0

The web dashboard. The only browser surface today is the approval widget at
`/ui`, which does three tabs and nothing else. v2.0.0 turns it into the whole
interface: browse the folder, edit a file in place, run a command, watch a
process, read the audit trail - without an agent in the middle and without
pasting a token into a terminal.

- [ ] A file explorer over `/list`, with read and write through the existing routes.
- [ ] A Monaco editor, saving through `/write` and `/patch` with `if_mtime_ns`.
- [ ] An xterm.js terminal, one command per line, through `/exec`.
- [ ] Approvals and audit views: the pending queue, and the JSONL log searchable.
- [ ] A process manager and system metrics, from `/processes`, `/kill` and `/info`.

## v2.1.0

A hub for several devices. One tunnel per machine works until you have three of
them. v2.1.0 registers each device with a hub, pairs it once, and keeps the
connection outbound from the device, so no router port is ever opened. The hub
routes a request to the right machine, notices when one stops answering, and can
revoke a device that is gone without visiting it.

- [ ] Device registration and a one-time pairing code.
- [ ] Outbound-only connections from each device to the hub.
- [ ] Routing by device and workspace in the request path.
- [ ] Heartbeat, with a device marked unreachable rather than silently failing.
- [ ] Remote revocation that takes effect on the device's next connection.

## v2.2.0

Developer tools, as routes rather than as shell strings. `git status` through
`/exec` works and always will, but a typed route can refuse a destructive
operation, keep a lock, and report a structured result instead of a wall of
text. Same for containers, services, ports and deploys.

- [ ] Git management: status, diff, commit, branch, with a refusal for the destructive cases.
- [ ] Docker: list, start, stop, logs, with the same approval gate as `/spawn`.
- [ ] PM2 and systemd units: list, restart, read the journal.
- [ ] Preview ports: a named port published through the tunnel for a fixed time.
- [ ] Build and deploy jobs that run detached, report progress and keep their output.

## v2.3.0

Several agents on one folder, properly. Named tokens and advisory locks tell
agents apart and ask them to be polite; neither is enforcement. v2.3.0 adds a
queue so work can be handed over rather than raced, a lease that is checked
rather than suggested, and a conflict report when two agents touch one file.

- [ ] A persistent task queue that survives a restart.
- [ ] Agent identity beyond a token: a name, a role, and what it is working on.
- [ ] Workspace leases that a write checks before it happens.
- [ ] Conflict detection when two agents edit one path in the same window.
- [ ] Parallel execution controls: how many agents, on what, with what limits.

## v2.4.0

Reliability, so a long job is not a coin toss. A transfer that dies at 90
percent, a quota nobody set, a process table that forgets on restart, and no way
back from a bad afternoon - these are the things that make a tool untrustworthy
after a week of use.

- [ ] Resumable transfers, so a large read or write continues instead of restarting.
- [ ] Resource quotas: disk, log bytes, trash size, per agent and per workspace.
- [ ] Persistent process tracking, so a restart does not orphan what it started.
- [ ] Backup and recovery of the workspace and the `.folderhost` state.
- [ ] Load and failure testing: many agents, a full disk, a killed tunnel.

## v3.0.0

The platform release. Everything above assumes you can install it, update it,
and hand it to a second person. v3.0.0 is where that stops being a README
section and becomes a product: an installer per platform, updates that do not
lose your settings, teams with more than one human, and a surface other people
can build on - reviewed by someone who did not write it.

- [ ] Installers for Windows, macOS and Linux, with the service registration done for you.
- [ ] Automatic updates with a signed manifest and a rollback.
- [ ] Team management: several humans, each with a role.
- [ ] A Python SDK and a plugin interface for custom routes.
- [ ] An external security assessment, published in full.

## How a release is judged

The same three questions every time. Does the code do what the paragraph above
says, and nothing more? Is there a test that fails when it stops doing it? Does
`SECURITY.md` still tell the truth about what is and is not confined? A release
that cannot answer all three is not finished, whatever its number.
