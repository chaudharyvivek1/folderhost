# Running it for real

Everything the API does is bounded by one fact: a command started through
`/exec` has the rights of the account running the server. The path jail bounds
the *API*; it does not bound a *process*. So the first decision is not which
flags to set — it is which of three deployment profiles you are running, and
what each of them actually stops.

Pick one with `FOLDERHOST_PROFILE`, and the server checks it at startup:

```bash
FOLDERHOST_PROFILE=personal   # default
FOLDERHOST_PROFILE=shared
FOLDERHOST_PROFILE=hardened
```

A profile that is not satisfied is not a warning. The server **refuses to
start**, and lists *every* unmet requirement rather than the first one, so one
attempt is enough to learn everything that is wrong:

```
folderhost: refusing to start: the 'hardened' profile is not satisfied.
  - The hardened profile requires verified container isolation and none was
    detected (sandbox is 'none'). Run the Docker image (docker compose up) or
    install bubblewrap and set FOLDERHOST_SANDBOX=bwrap; the hardened profile
    refuses to start without one.
Fix the items above, choose another FOLDERHOST_PROFILE, or read
docs/PRODUCTION.md for what each profile actually provides.
```

## The three profiles

| Profile | Boundary | Refuses to start when | For |
|---|---|---|---|
| `personal` | none — commands run natively as your account | the account is privileged (root/Administrator) and `FOLDERHOST_ALLOW_ELEVATED=1` is not set | your own machine, your own folder, an account that is not privileged |
| `shared` | the operating system's file permissions, on a dedicated unprivileged account | the process is elevated, the account is the machine's administrator, or the account cannot be determined | a server, a VM, anything reachable by somebody else |
| `hardened` | a container or bubblewrap namespace | isolation cannot be verified at startup | anything exposed to the internet through a tunnel |

The one-line honest version of each, which is also what `/info` prints:

- `personal` — **native execution**: commands run with the rights of this
  account and are not confined by a sandbox.
- `shared` — **a separate account, not a sandbox**: the operating system's file
  permissions are the boundary.
- `hardened` — **container isolation, verified at startup**.

None of the three is complete process isolation. That sentence is in the code,
in `/info`, and in the table below, because a security feature that is described
more strongly than it is built is worse than no feature at all.

## What each profile defends against — and what it does not

| | `personal` | `shared` | `hardened` |
|---|---|---|---|
| API cannot name a path outside the folder (Promise A) | yes | yes | yes |
| A shell command cannot read `~/.ssh`, `~/.aws`, browser profiles | **no** | partly — only what that account cannot read | yes, subject to what is mounted |
| "It deleted the wrong folder" stops at the OS | **no** | yes | yes |
| A kernel or interpreter escape is contained | **no** | **no** — the kernel is shared | **no** — a container shares the host kernel |
| A hostile process racing the API between check and open | **no** | reduced, not removed | yes |
| Survives a container started `--privileged` or with `/` bind-mounted | — | — | **no** |
| Machine identity (`/etc/passwd`, hostname) hidden from a command | **no** | **no** | bwrap: no (`/etc` is read-only-bound for DNS and TLS) |
| Network egress blocked by default | **no** | **no** | no — `FOLDERHOST_SANDBOX_NET=0` is a separate decision |
| Secrets outside the workspace protected from a command | **no** | only as far as the account's permissions go | yes, unless they are mounted in |

If a row above says "no", no role, approval, lock or token changes it. Those
controls sit *above* the shell; the profile is what sits *around* it.

## personal — native execution

The default, and the right answer for a laptop where you are the only user and
the account is not privileged.

```bash
FOLDERHOST_PROFILE=personal
FOLDERHOST_ROOT=~/folderhost-box
FOLDERHOST_TOKEN=…
```

Nothing is confined. A command can read your SSH keys, your cloud credentials,
your browser profile and every other project on the disk. That is not a bug in
the jail; the jail guards paths, not processes. Run `/selftest` and read
`"confined": false` if you want the machine to confirm it.

**If the account is privileged** — root, or an elevated Administrator shell —
the profile refuses to start until you say so in writing:

```bash
FOLDERHOST_ALLOW_ELEVATED=1
```

That variable is a record of a decision, not a mitigation. With it set, `/info`
still reports `elevated: true` and still says a command through `/exec` can
change anything on the machine. Prefer `shared` on any machine you do not
personally own.

## shared — a dedicated unprivileged account

This is the profile that matches what the API promises, and the one most
installs should use on a server.

```bash
FOLDERHOST_PROFILE=shared
```

It refuses to start when the process is elevated, when the account is the
machine's administrator account, or when the account cannot be determined at
all — because in each of those cases the boundary it claims does not exist.

The account, once, as an administrator:

```bash
# Linux
sudo useradd --system --create-home --shell /usr/sbin/nologin fhagent
sudo setfacl -R -m u:fhagent:rwx ~/folderhost-box
sudo setfacl -R -d -m u:fhagent:rwx ~/folderhost-box
sudo -u fhagent /path/to/venv/bin/python -m folderhost up
```

```powershell
# Windows, in an elevated shell, once
net user fhagent * /add
icacls "C:\Users\fhagent\folderhost-box" /inheritance:r /grant:r "fhagent:(OI)(CI)M"
# then sign in as fhagent and run folderhost there, never as Administrator
```

The installer offers to do this, and asks before it does:

```bash
./deploy/install.sh --profile shared          # asks before creating anything
./deploy/install.sh --profile shared --yes    # unattended; you have read this page
```

It never adds the execution account to `sudo`, `wheel`, `adm` or
`Administrators`, and it says so in its output. An execution account with
administrator rights is precisely what this profile exists to avoid.

Two limits worth stating plainly:

1. **A separate account is not a sandbox.** A kernel or interpreter escape
   reaches the whole machine, because the kernel is shared. What you get is that
   an ordinary bug — a wrong path, a recursive delete, a `rm -rf ~` — stops at
   the account instead of at your files.
2. **Startup verifies the account, not the ACLs.** It can see that the process
   is unprivileged; it cannot see that the folder's permissions are right. Check
   them yourself, once, and after anyone else touches the box.

## hardened — verified container isolation

For anything a tunnel can reach.

```bash
FOLDERHOST_PROFILE=hardened
FOLDERHOST_SANDBOX=bwrap        # Linux; or run the Docker image, which is the jail
FOLDERHOST_REQUIRE_SANDBOX=1
```

```bash
docker compose up -d --build    # the container is the jail
```

The profile refuses to start when no sandbox can be verified: `sandbox: "none"`
on Linux without bubblewrap, on Windows without the Docker image (WSL2
backend), or any sandbox value this build does not recognise. That refusal is
the feature. A hardened install that silently fell back to native execution
would be the worst outcome available.

Three things it does not do, all of which are easy to undo by accident:

- **A container shares the host kernel.** A kernel exploit is not contained.
- **`--privileged`, or binding `/` (or `C:\`) into the container**, gives back
  most of what the container was for. Do not do either to make a build work.
- **Egress is a separate decision.** `FOLDERHOST_SANDBOX_NET=0` cuts the network
  inside the sandbox; expect `pip install` and `git fetch` to fail when it is
  off. bubblewrap's `/etc` is read-only-bound, so `/etc/passwd` and machine
  identity stay visible.

Verification is at startup, not continuously: `/selftest` is the honest check
after the fact, and it decides the verdict on the host side rather than trusting
a command's exit code.

## What `/info` tells you

`POST /info` carries the profile, its verdict and the words above — not a
reassuring adjective:

```json
{
  "sandbox": "none",
  "elevated": true,
  "isolated": false,
  "profile": {
    "profile": "shared",
    "satisfied": false,
    "unmet": ["The shared profile must not run elevated, but this process has root/Administrator rights, so the account boundary does not exist. Start folderhost as the dedicated account instead, for example 'sudo -u fhagent python -m folderhost up', or use the hardened profile"],
    "requirements": ["the process must not run elevated (no root, no Administrator)", "…"],
    "isolation": "a separate account, not a sandbox: the operating system's file permissions are the boundary",
    "limitations": ["a separate account is not a sandbox: a kernel or interpreter escape reaches the whole machine, because the kernel is shared", "…"],
    "privileges": "this process has root/Administrator rights: a command through /exec can change anything on this machine",
    "account": "root",
    "is_admin_account": true
  }
}
```

Read three fields before you trust an install: `satisfied`, `elevated` and
`isolation`. If `satisfied` is false the server should not have started at all,
and the fact that it did means something upstream — a supervisor, a container
entrypoint — bypassed the startup check.

## Install

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/install.sh | bash
./deploy/install.sh --profile shared
```

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1
powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1 -Profile shared
```

Both check Python ≥ 3.10, create `./venv`, install the three dependencies, write
a `.env` with a fresh token if there is not one already, and print what the
chosen profile does and does not isolate. Neither starts a service, changes a
shell profile or touches the registry.

- `--profile` / `-Profile` takes `personal`, `shared` or `hardened`; the default
  is `personal`, or `FOLDERHOST_PROFILE` when it is set.
- Creating an account and changing ACLs each ask first. `--yes` / `-Yes` skips
  the questions and is meant for unattended installs where a human has read this
  page — it does not make anything safer.
- Neither installer ever grants administrator rights to the account that runs
  commands, and both warn if the account is already in an administrator group.
- An elevated `personal` install writes `FOLDERHOST_ALLOW_ELEVATED=1` only after
  you confirm it; declining stops the install.

## Updates

There is **no self-updater**, on purpose. A tool that holds a shell and can
fetch and execute its own updates is a supply-chain risk larger than the
convenience it buys.

```bash
git pull
# read CHANGELOG.md, then
python -m folderhost up
```

`GET /healthz` returns the version, so a supervisor can watch it. `SECURITY.md`
lists what each release changed.

## Teams

There is no team object, and there does not need to be one. A person is a named
token with a role:

```bash
FOLDERHOST_TOKENS=alice:<tok>:developer,bob:<tok>:operator,carol:<tok>:viewer
FOLDERHOST_TOKEN_TTL=86400
```

`POST /tokens` lists them with the time left; `POST /revoke {"name"}` removes
one without a restart. A workspace can lower any of them (Phase 3), so
`carol`'s viewer token is a viewer everywhere and `bob`'s operator token is a
viewer in the read-only workspace.

That is the whole model: role per token, ceiling per workspace, revocation per
name. If you need groups, give the group a token. None of it is a substitute for
a profile: roles bound what the API will *do*, the profile bounds what the
machine will *allow*.

## Plugins

A plugin is a **declaration**, not code:

```json
{"tools": [
  {"name": "compose.ps", "summary": "running containers", "kind": "read",
   "argv": ["docker", "compose", "ps"], "timeout": 20}
]}
```

```bash
FOLDERHOST_PLUGINS=plugins.json
```

It appears in `POST /tools` with `plugin: true` and runs exactly like a built-in:
fixed argv, no shell, a timeout, and the approval gate if `kind` is `mutate`.
Nothing is imported and nothing is evaluated — a plugin cannot do anything the
catalogue could not already do, which is the only kind of plugin worth having in
a process that holds a shell.

## The SDK

`clients/python/folderhost_client.py`, standard library only:

```python
from folderhost_client import Client

box = Client("https://your-tunnel.trycloudflare.com", token="…", workspace="app")
box.info()["profile"]["satisfied"]   # the field to check first
box.info()["elevated"]
box.read("README.md")["content"]
box.write("notes.md", "hello\n", if_sha256=box.read("notes.md")["sha256"])
box.exec("npm test", timeout=300)
box.add_job("build", {"dir": "web"})
```

Every method is one POST, so `box.call("/anything", {...})` reaches the rest of
the API without waiting for a helper.

## Before you call it production

- [ ] `FOLDERHOST_PROFILE` is set explicitly in `.env`, not left to the default
- [ ] `POST /info` says `profile.satisfied: true` and names the profile you chose
- [ ] `POST /info` says `elevated: false`, or you have accepted the opt-in and
      written down why
- [ ] the profile's own requirement holds: unprivileged dedicated account for
      `shared`, a verified sandbox for `hardened`
- [ ] `FOLDERHOST_APPROVALS=1` and the widget is reachable
- [ ] `FOLDERHOST_MIN_FREE_MB` set to something real
- [ ] A named tunnel, not a quick one, with Cloudflare Access in front
- [ ] `FOLDERHOST_AUDIT_LOG` set, and `POST /audit` returns entries
- [ ] `FOLDERHOST_ALLOW_IPS` if the callers have stable addresses
- [ ] No secrets inside the workspace — `.env`, keys, tokens
- [ ] `FOLDERHOST_TOKEN_TTL` set, and `/revoke` tested once
- [ ] A backup taken, and a restore tried at least once by hand

That list is the honest difference between "it works on my machine" and
"somebody else can run it". The first four items are the ones that decide how
much a mistake costs.
