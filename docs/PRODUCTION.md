# Running it for real

Everything the API does is bounded by one fact: a command started through
`/exec` has the rights of the account running the server. This page is about
choosing that account, and about the pieces around it.

## Install

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/install.sh | bash
```

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1
```

Both check Python ≥ 3.10, create `./venv`, install the three dependencies, and
write a `.env` with a fresh token if there is not one already. Neither starts a
service, changes a shell profile or touches the registry. The Windows one warns
if the shell is elevated.

## The account is the security boundary

Nothing else on this page matters as much.

| | What it means |
|---|---|
| **Root / Administrator** | every command an agent runs can change anything on the machine. No role, lock or approval changes that. |
| **An ordinary user** | commands can still read that user's files — `~/.ssh`, browser profiles, `.env` files — and nothing else. |
| **A dedicated unprivileged account** with ACLs on the box folder | commands can reach the box and little else. This is the only setting that matches what the API promises. |

`POST /info` now answers `elevated: true` when the process can do everything,
with a sentence saying so. That is the single most useful field in the response:

```json
{"sandbox":"none","elevated":true,
 "isolation_note":"running with administrator rights: a command through /exec can change anything on this machine"}
```

The dedicated-account recipe, which the installers deliberately do not perform
for you:

```powershell
# Windows, as an administrator, once
net user fhagent "a-long-password" /add
icacls "C:\Users\fhagent\folderhost-box" /grant "fhagent:(OI)(CI)F"
# then run folderhost *as fhagent*, never as yourself
```

```bash
# Linux
sudo useradd --system --create-home --shell /usr/sbin/nologin fhagent
sudo chown -R fhagent: ~/folderhost-box
sudo -u fhagent python -m folderhost up
```

With that in place, "it deleted the wrong folder" stops at the operating system.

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
name. If you need groups, give the group a token.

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
box.info()["elevated"]          # the field to check first
box.read("README.md")["content"]
box.write("notes.md", "hello\n", if_sha256=box.read("notes.md")["sha256"])
box.exec("npm test", timeout=300)
box.add_job("build", {"dir": "web"})
```

Every method is one POST, so `box.call("/anything", {...})` reaches the rest of
the API without waiting for a helper.

## Before you call it production

- [ ] `POST /info` says `elevated: false`
- [ ] folderhost runs as an account that cannot administer the machine
- [ ] `FOLDERHOST_APPROVALS=1` and the widget is reachable
- [ ] `FOLDERHOST_MIN_FREE_MB` set to something real
- [ ] A named tunnel, not a quick one, with Cloudflare Access in front
- [ ] `FOLDERHOST_AUDIT_LOG` set, and `POST /audit` returns entries
- [ ] `FOLDERHOST_ALLOW_IPS` if the callers have stable addresses
- [ ] No secrets inside the workspace — `.env`, keys, tokens
- [ ] `FOLDERHOST_TOKEN_TTL` set, and `/revoke` tested once
- [ ] A backup taken, and a restore tried at least once by hand

That list is the honest difference between "it works on my machine" and
"somebody else can run it".
