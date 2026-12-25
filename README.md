# folderhost

**Docs site:** <https://chaudharyvivek1.github.io/folderhost/> — every markdown file in this repository, rendered as a website (`docs/`).

**Give a remote AI an API to exactly one folder on your machine — behind one password.**

`folderhost` hosts a *folder*, not a PC. It is a small self-hosted HTTP API that
exposes exactly one directory: run commands with it as the working directory,
read and write files in it, list it, search it. It binds to `127.0.0.1` and is
meant to be published through a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-tunnel/), so
you hand your agent a URL and a token and nothing else.

The jail is on **paths**, not on processes. Every route refuses a path outside
the folder; a command started through `/exec` or `/spawn` still has the rights of
your user account, which is the whole machine. Keep that difference in mind:
folderhost scopes the API to a folder, it does not confine the shell to one.

```
your AI agent ──HTTPS──> cloudflared ──> 127.0.0.1:8787 ──> folderhost ──> ~/box
                                                        (token + path jail)
```

Commands run as your user, so they use your CPU, RAM, GPU and disk: real
builds, real tests, real `pip install`. That is the point — and that is also
the risk. Read [Security model](#security-model) before you expose it.

---

## Features

- **One folder, enforced.** Every path is resolved (symlinks included) and must
  stay inside `FOLDERHOST_ROOT`; anything else is `403`.
- **One password.** A bearer token on every route, compared in constant time,
  with an IP lockout after repeated failures.
- **Terminal, not just files.** `POST /exec` runs a real shell command with a
  timeout, an output cap, process-group kill on timeout, and a sanitised
  environment (your shell's secrets are not inherited).
- **File API.** read / write / append / list / mkdir / move / delete / search,
  binary-safe via base64.
- **Bounded by design.** Max timeout, max output, max file size, max parallel
  commands — a runaway agent cannot fork-bomb the box or flood the tunnel.
- **Long-running processes, opt-in.** `POST /spawn` starts a dev server that
  outlives the request, with a lifetime, a cap and a size-capped log. Off by
  default, because a spawned process is not sandboxed either.
- **Audit log.** One JSON line per action: who, what, exit code, duration.
- **Three isolation levels.** plain process → `bubblewrap` (Linux) → Docker, with
  `/selftest` to prove which one you are actually running.
- **Works with any agent.** Plain REST + OpenAPI at `/docs`, an OpenAI
  function-calling schema in `ai-tools.json`, and an MCP server for Claude
  Desktop / Cursor.

## Quick start - one command

```bash
pip install folderhost          # from PyPI
python -m folderhost up
```

Or from source:

```bash
git clone https://github.com/chaudharyvivek1/folderhost.git
cd folderhost
pip install -r requirements.txt
python -m folderhost up
```

On Windows you can also double-click **`start.cmd`**; on Linux/macOS run
`./start.sh`. Same thing.

That single command does everything:

1. creates **`.env`** next to the project if it does not exist, with a fresh
   random password, and tells you to edit it,
2. starts the API on `127.0.0.1:8787`,
3. starts the **Cloudflare tunnel** and waits for the public https URL,
4. **runs a real command through that public URL** to prove the terminal works,
5. prints the URL and the password together, ready to paste, and writes them to
   `.folderhost/handover.txt` and `.folderhost/ai-prompt.md`,
6. stays up until you press Ctrl+C (which stops both processes).

What you get:

```
  [1/3] starting folderhost ...
  [1/3] server up on http://127.0.0.1:8787
  [2/3] tunnel up: https://random-words-here-1234.trycloudflare.com
  [3/3] testing the terminal through the public URL ...

==========================================================================
  FOLDERHOST 1.6.0 - LIVE
==========================================================================
  URL       https://random-words-here-1234.trycloudflare.com
  TOKEN     Tb9KFovDmCobfJ6YwALXP5HA-DlM6tDn_aoh544PWq8
  FOLDER    D:\Vivek\box
  SANDBOX   none  (terminal is NOT confined; the API still is)

  TERMINAL TEST: PASSED   exit 0, stdout 'folderhost-ok'

  --- paste these two lines into your AI ---------------------------
  URL:   https://random-words-here-1234.trycloudflare.com
  Token: <hidden, 43 chars> - in .folderhost/ai-prompt.md

  --- run a command yourself (PowerShell) --------------------------
  curl.exe -sS "https://.../exec" -H "Authorization: Bearer <token>" \
           -H "Content-Type: application/json" -d "{\"cmd\":\"dir\"}"
==========================================================================
```

`TERMINAL TEST: PASSED` means the round trip worked: HTTPS tunnel → API → a real
shell on your machine → output back. If it says `FAILED`, nothing is handed
over; the `[server]` and `[tunnel]` lines above say why.

### Something wrong? One command, one paste

```bash
python -m folderhost doctor
```

It checks the `.env`, the folder (exists, writable, what is in it), the running
server (port, `/healthz`, `/info`, a live terminal test), `cloudflared`, and the
last audit entries - then prints a single block ending in either
`ALL CHECKS PASSED` or a numbered list of what to fix. **The password is never
printed**, only its length, so the block is safe to paste into a chat or an
issue.

### Changing the password without ever seeing it

```bash
python -m folderhost rotate          # writes a new one into .env, prints only its length
python -m folderhost rotate --show   # print it too, if you really need it
```

Then Ctrl+C the running window and `up` again. The old password stops working
the moment the server restarts, and the public URL changes with it. There is no
need to copy the secret through a terminal, a screenshot or a chat window to
rotate it.

### Showing someone a page

```bash
python -m folderhost page ./site     # writes a ready-made index.html
python -m folderhost share ./site    # serves it and prints the URL
```

`page` writes the built-in page (about 3.2 KB) into the folder, filling in the
real folder path. `--force` replaces an existing `index.html`. No pasting, no
downloading, no here-string quoting to get wrong.

One command, one window: starts a static server on that folder, opens a tunnel,
checks the public URL answers, and prints it. It **refuses** to publish a folder
containing `.env`, `.folderhost`, `.git`, `.ssh`, `id_rsa` or a `*.pem`/`*.key`,
because this server has no password — `--force` overrides if you mean it. Serve
a subfolder (`./site`), never your box root.

### Proving it actually works

```bash
python -m folderhost up        # in one window
python -m folderhost demo      # in another
```

`demo` does through the API exactly what you want an agent to do: writes
`folderhost-demo/calc.py` containing a deliberate bug, runs it, checks that it
fails with an AssertionError, writes the fix, runs it again, reads the file
back and lists the folder. Every step is an HTTP call, so a PASS means the API
is usable, not just reachable.

### The one file you edit

`.env`, created for you on first run:

```ini
# 1) THE FOLDER the agent may use. The API cannot name anything outside it.
FOLDERHOST_ROOT=D:\Vivek\box

# 2) THE PASSWORD. Whoever has this AND the URL gets a terminal on this computer.
FOLDERHOST_TOKEN=Tb9KFovDmCobfJ6YwALXP5HA-DlM6tDn_aoh544PWq8

# 3) Local port. Change only if something else uses 8787.
FOLDERHOST_PORT=8787

# Optional, all defaulted:
FOLDERHOST_MAX_TIMEOUT=300
FOLDERHOST_AUDIT_LOG=D:\Vivek\box\.folderhost\audit.log
FOLDERHOST_SANDBOX=auto
FOLDERHOST_REQUIRE_SANDBOX=0

# Long-running processes - off unless you ask
FOLDERHOST_ALLOW_SPAWN=1
FOLDERHOST_MAX_PROCESSES=5
FOLDERHOST_SPAWN_TTL=3600
FOLDERHOST_SPAWN_LOG_BYTES=1048576

# Optional hardening
FOLDERHOST_SECURITY_HEADERS=1
# FOLDERHOST_ALLOW_IPS=203.0.113.7,198.51.100.0/24
```

Change the folder or the password, run `python -m folderhost up` again, done. A
new password: `python -m folderhost token`. `.env` is gitignored - never commit
it, it is the key to your machine.

### Useful variants

```bash
python -m folderhost up --no-tunnel            # local only, no Cloudflare
python -m folderhost up --root D:\Vivek\box    # pick the folder once, saved to .env
python -m folderhost up --port 9000            # different local port
python -m folderhost up --check https://...    # test an existing URL with .env's token
python -m folderhost up --verbose              # show all cloudflared output
python -m folderhost serve                     # plain server, no tunnel (advanced)
python -m folderhost doctor                    # health report, no password, safe to paste
python -m folderhost rotate                    # new password in .env, never printed
python -m folderhost token                     # show the password from .env (deliberate)
python -m folderhost token --new               # print a fresh one, unsaved
python -m folderhost share D:\Vivek\box\site    # publish a folder (no password) and print the URL
python -m folderhost page D:\Vivek\box\site     # write a ready-made index.html into a folder
python -m folderhost demo                      # prove write -> run -> fail -> fix -> pass
```

### Windows notes

- PowerShell 5.1 does **not** support `&&`. Use `;` or one command per line.
- Use `python -m pytest` and `python -m folderhost`, not the bare `pytest` /
  `folderhost` scripts (they land in a Scripts folder that is often not on PATH).
- Commands sent to `/exec` run through **cmd.exe**, so a command is Windows
  syntax (`dir`, `type`, `%VAR%`), not `bash`.
- `bwrap` is Linux-only: on Windows `FOLDERHOST_SANDBOX=auto` resolves to
  `none` and the handover says `terminal is NOT confined; the API still is`.
  For a real jail use the Docker compose file or run the server in WSL2.
- No `cloudflared` yet? The launcher says so and prints
  `winget install --id Cloudflare.cloudflared`. Install it, open a new
  terminal, run `up` again.
- Already downloaded `cloudflared.exe` into some folder (e.g. `D:\cloudflared`)?
  You do not need PATH: add one line to `.env` and run `up` again:

  ```ini
  FOLDERHOST_CLOUDFLARED=D:\cloudflared\cloudflared.exe
  ```

  A folder works too, and is more forgiving:

  ```ini
  FOLDERHOST_CLOUDFLARED=D:\cloudflared
  ```

  The launcher looks inside it for `cloudflared.exe`, `cloudflared`, or a
  downloaded `cloudflared-windows-amd64.exe` (archives like `.zip`/`.tgz` are
  ignored). If the path is wrong it prints what the folder actually contains,
  and `--cloudflared PATH` does the same for a single run without editing
  `.env`.

### Prefer to do it by hand

```bash
python -m folderhost token > /tmp/tok
export FOLDERHOST_ROOT="$HOME/box" FOLDERHOST_TOKEN="$(cat /tmp/tok)"
python -m folderhost serve                     # window 1
cloudflared tunnel --url http://127.0.0.1:8787  # window 2
```

For a stable hostname on your own domain, see
`deploy/cloudflared-config.yml.example`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

**178 tests**: 18 traversal shapes, symlink escapes in both directions, token
spoofing and lockout, timeouts, output caps, `.env` handling, cloudflared
discovery, the doctor report, and one real end-to-end launch that starts a
server and runs a command through it.

One test skips when bubblewrap is absent; on Windows a few more skip because
creating symlinks there needs Developer Mode or admin.

> Use `python -m pytest`, not bare `pytest` — on Windows the script lands in a
> `Scripts` folder that is often not on PATH.

## What you hand the AI

```
URL    https://your-tunnel.trycloudflare.com
TOKEN  your FOLDERHOST_TOKEN
```

Then either paste `ai-tools.json` into the model's `tools`, or point an MCP
client at `mcp_server.py`. Both are shown in
[docs/AI-CLIENT.md](docs/AI-CLIENT.md), including a system prompt that keeps
the agent inside the folder.

## API at a glance

| Method | Route | Does |
|---|---|---|
| `GET` | `/healthz` | liveness, no token |
| `GET/POST` | `/info` | machine, disk, limits |
| `POST` | `/exec` | run a shell command and wait for it |
| `POST` | `/spawn` | start a command that outlives the request |
| `POST` | `/processes` | list the spawned processes being tracked |
| `POST` | `/kill` | stop one spawned process |
| `POST` | `/logs` | read a spawned process's output |
| `GET` | `/ui` | the approval + processes widget (no token; it asks for one) |
| `POST` | `/approvals` | pending approvals and the active rules |
| `POST` | `/decide` | allow or deny one approval |
| `POST` | `/lock` | take a short lease on a path |
| `POST` | `/unlock` | release one you hold |
| `POST` | `/locks` | everything currently locked |
| `POST` | `/patch` | replace exact text in a file, refusing to guess |
| `POST` | `/stat` | size and version of a path, without its contents |
| `POST` | `/trash` | what `/delete` has removed, and how much space it holds |
| `POST` | `/restore` | put a deleted file or folder back |
| `POST` | `/purge` | the only route that really destroys |
| `POST` | `/history` | the versions `/write` and `/patch` replaced |
| `POST` | `/revert` | go back to one of them |
| `POST` | `/tokens` | who holds a credential, and how long it has left |
| `POST` | `/revoke` | kill one token now, without a restart |
| `POST` | `/running` | commands executing right now |
| `POST` | `/mcp` | the same tools over MCP Streamable HTTP |
| `POST` | `/oauth/token` | client-credentials token for MCP clients |
| `POST` | `/workspaces` | what this instance serves, and what was skipped |
| `POST` | `/audit` | the tail of the audit log (owner only) |
| `GET` | `/studio` | the dashboard, as one self-contained page |
| `POST` | `/tools` | the closed catalogue of git, port, docker and service tools |
| `POST` | `/tool` | run one |
| `POST` | `/jobs` | add work to a queue that survives a restart |
| `POST` | `/jobs/claim` | take one, under a lease |
| `POST` | `/jobs/complete` · `/jobs/fail` | finish it |
| `POST` | `/orphans` | what was running before a crash, and what still is |
| `POST` | `/backup` · `/backups` | a tar.gz of the workspace |
| `POST` | `/quota` | free disk against the floor |
| `POST` | `/uploads` | start a resumable upload |
| `POST` | `/uploads/chunk` | send one chunk |
| `POST` | `/uploads/finish` | verify and place it |
| `POST` | `/read` | read a file (text or base64) |
| `POST` | `/write` | create / overwrite / append |
| `POST` | `/list` | walk a directory |
| `POST` | `/mkdir` | create a directory |
| `POST` | `/move` | rename / move |
| `POST` | `/delete` | delete file or tree |
| `POST` | `/search` | grep-like content search |
| `GET` | `/selftest` | prove whether commands are really confined |

Full request/response shapes: [docs/API.md](docs/API.md). Swagger at `/docs`
when `FOLDERHOST_DOCS=1` (off by default: an unauthenticated schema is a free
map of the API).

## Long-running processes

`/exec` waits for the command and kills its process tree when the request ends,
so `npm run dev` cannot survive. `POST /spawn` starts a command in its own
process group, drains its stdout and stderr into a size-capped log file, and
returns at once. `POST /processes`, `POST /kill` and `POST /logs` list, stop and
read those processes.

```bash
curl -sS $URL/spawn -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"cmd":"npm run dev","cwd":"web"}'
```

Spawning is off by default (`FOLDERHOST_ALLOW_SPAWN=1` turns it on), a process
is reaped after an hour (`FOLDERHOST_SPAWN_TTL`), and tracked processes are
killed when the server stops. The registry is in memory, so a restart forgets
them. A spawned process is not sandboxed - the same
caveat as `/exec`. Full reference: [docs/SPAWN.md](docs/SPAWN.md).

### Browser automation and screenshots

A Chrome-protocol browser is almost always already installed - Chrome, Edge or
Chromium - so rendering a page needs no download. For a separate Chromium that
is not your daily browser:

```powershell
winget install --id Chromium.Chromium
```

On macOS: `brew install --cask chromium`. On Debian/Ubuntu:
`sudo apt install chromium`.

Then render a page to a PNG:

```json
{"cmd": "\"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe\" --headless=new --disable-gpu --hide-scrollbars --window-size=1200,820 --user-data-dir=\"C:\\Users\\me\\box\\.folderhost\\chrome\" --screenshot=\"C:\\Users\\me\\box\\shot.png\" http://127.0.0.1:3000"}
```

Pull the result back with `POST /read {"path": "shot.png", "encoding": "base64"}`.

**Use absolute paths for `--screenshot` and `--user-data-dir`.** Chrome resolves
them against its own working directory, not the request's, and a relative
`--screenshot=shot.png` fails with `Access is denied. (0x5)` - the one detail
worth getting right the first time.

Two habits worth keeping:

- Point `--user-data-dir` at `.folderhost/chrome`. The profile stays out of the
  folder listing, and the file API already refuses `.folderhost`, so a stray
  profile cannot be served by accident.
- Pair it with `/spawn`: start the dev server, screenshot it, and read the build
  output from `/logs`. That is a real check - the page rendered, the server
  compiled - without a browser window on the host.

## As a library

The Studio's panels are published as React components:

```bash
npm install @folderhost/react
```

```jsx
<FolderhostProvider url={url} token={token}><Studio /></FolderhostProvider>
```

Or one script tag from a CDN — no build step, no bundler. Source and the recipe:
[packages/react](packages/react/README.md).

## On a VPS, in one command

```bash
curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/vps-setup.sh | sudo bash
```

Installs the packages, creates an unprivileged `fhagent` account, clones into
`/opt/folderhost`, writes a `.env` with approvals on and a disk floor, installs
a hardened systemd unit, starts it, and prints the token once. Safe to run
twice; `--dry-run` shows what it would do without touching anything.

## Running it for real

Installers for Linux, macOS and Windows; a Python client with no dependencies;
plugins that are declarations rather than code; and the one signal that matters
more than any other — `POST /info` answers `elevated: true` when the process can
change anything on the machine.

There is **no self-updater**, on purpose: a tool that holds a shell and can
fetch and execute its own updates is a supply-chain risk larger than the
convenience. `git pull`, read the changelog, restart.

[docs/PRODUCTION.md](docs/PRODUCTION.md) has the dedicated-account recipe, the
teams model (a person is a named token with a role), and the pre-production
checklist.

## Reliability

Spawns are journalled, so a crash leaves a trail instead of a mystery — `/orphans`
says what was running and whether the pid is still alive, and kills nothing,
because a reused pid is not an identity.

`FOLDERHOST_MIN_FREE_MB=500` refuses writes and spawns with `507` before the disk
fills. `scripts/loadtest.py` measures it: [docs/LOAD-TEST.md](docs/LOAD-TEST.md). `POST /backup` takes a tar.gz of the workspace, skipping `.git`,
`node_modules` and `.folderhost`. Resumable uploads are `/write` with `append`
plus `/stat` to see how far you got. [docs/RELIABILITY.md](docs/RELIABILITY.md).

## Several agents at once

A queue that survives a restart, locks that do too, and conflicts detected by
content rather than by clock:

```bash
curl -sS $URL/jobs -H "Authorization: Bearer $TOK" -d '{"title":"build web"}'
curl -sS $URL/jobs/claim -H "Authorization: Bearer $TOK" -d '{"lease_s":600}'
```

`POST /read` returns the file's `sha256`; send it back as `if_sha256` on a write
and a mismatch is a `409` naming both hashes — the check that survives a copy, a
checkout or a clock that disagrees. `FOLDERHOST_MAX_PER_AGENT=1` stops one agent
taking every execution slot. [docs/MULTI-AGENT.md](docs/MULTI-AGENT.md).

## Developer tools

Ten commands with a fixed argv each — git status, diff, log, branches, show and
pull; listening ports; `docker ps`; `pm2 jlist`; `systemctl list-units`. No
shell, so a path called `a;b.txt` is a path; refs are checked before git sees
them; every tool has a timeout and reports the argv that ran.

`git.pull` is the only one that mutates, and it needs `exec` **and** an approval
click. Restarting containers or services is deliberately absent — that belongs
behind an unprivileged account with `sudo` rules, not behind a route.
[docs/TOOLS.md](docs/TOOLS.md) explains the line.

## Several computers

A hub makes several machines one address. Each computer runs its own folderhost
behind its own tunnel; the hub holds the list and forwards by name.

```bash
FOLDERHOST_HUB_TOKEN=<a long random string>
python -m folderhost.hub
```

```bash
curl -sS $HUB/route -H "Authorization: Bearer $HUB_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"device":"vivek-pc","route":"/read","body":{"path":"README.md"}}'
```

The device's own answer comes back unchanged — its roles, approvals and audit
log still apply, because the hub holds a token, not a privilege. The registry is
a JSON file written `0600`; a device token never appears in a response.
Full detail: [docs/HUB.md](docs/HUB.md).

## The dashboard

`GET /studio` is the manual half of folderhost — the part you use without an AI.

Open `https://your-tunnel.trycloudflare.com/studio` in a browser, paste the
token once, and you get:

- **Files** — a tree you can expand, with sizes, and an editor beside it. Save
  sends the version you opened, so a file changed underneath you produces a
  `409` and a choice: reload it, or overwrite anyway.
- **Commands** — a runner with a working directory, a timeout, stdout and stderr
  told apart by colour, the exit code and how long it took. It is not an
  interactive shell; there is no PTY, and the placeholder says so.
- **Processes** — what is spawned, what is executing right now, and a Stop
  button. Click a row for its log.
- **Approvals** — the same gate the widget shows, with a countdown and a click.
- **Trash** — what `/delete` removed, with Restore.
- **Audit** — the tail of the log, filterable, owner-only.

The page holds the token in `localStorage` and sends it as a bearer header; it
never appears in a URL. It is one file with no CDN and no build step, so it
works on a machine with no internet beyond the tunnel. Full detail, including
what it deliberately does not do: [docs/STUDIO.md](docs/STUDIO.md).

The build plan and its phase briefs live in [docs/roadmap/README.md](docs/roadmap/README.md).

## Several folders

One instance can host several roots. Each is a workspace with its own ceiling:

```json
{"default": "app",
 "workspaces": [
   {"id": "app", "root": "D:/vrushatech", "role": "developer"},
   {"id": "nginx", "root": "C:/nginx/conf", "role": "viewer"}
 ]}
```

```bash
FOLDERHOST_WORKSPACES=workspaces.json
```

Every request picks one with a header, and no header means the default — so
nothing that worked before needs changing:

```
X-Folderhost-Workspace: nginx
```

A workspace's role is a **maximum, never a grant**: an `owner` token pointed at
a `viewer` workspace can read and nothing else. That is the point — the nginx
config is read-only for everyone, whatever token arrives.

Each root is its own jail, so `..` cannot climb from one into another. Trash,
history and locks are per workspace; spawned processes are not yet.
Full detail: [docs/WORKSPACES.md](docs/WORKSPACES.md).

Every route is also served under `/api/v2`, same handlers and same checks, so a
future breaking change has somewhere to live without moving today's paths.

## MCP over HTTP

The stdio bridge is for an agent on the same machine. A remote one points at
the tunnel URL instead:

```
URL   https://your-tunnel.trycloudflare.com/mcp
Auth  Authorization: Bearer <token>
```

Same nineteen tools, same roles, same audit log — a tool call is proxied to the
route it names, so there is one implementation and one capability check.

```bash
# clients that fetch their own token
FOLDERHOST_OAUTH_CLIENTS=cursor-agent:s3cret-value:developer
FOLDERHOST_OAUTH_TTL=3600
```

```bash
curl -sS $URL/oauth/token -d grant_type=client_credentials \
  -d client_id=cursor-agent -d client_secret=s3cret-value
```

No event stream, no sessions, no dynamic client registration — the honest list
is in [docs/MCP.md](docs/MCP.md), along with what each omission costs.

## Permissions and the widget

`/exec` and the read routes run on the token alone. The routes that destroy
something or start something that outlives the request - `spawn` and `delete` by
default - can be made to wait for a click first.

```bash
# in .env
FOLDERHOST_APPROVALS=1
FOLDERHOST_APPROVE_ROUTES=spawn,delete
FOLDERHOST_APPROVAL_TIMEOUT=120
FOLDERHOST_APPROVAL_DEFAULT=deny
```

Then open `http://127.0.0.1:8787/ui` (or your tunnel URL plus `/ui`) in a
browser, paste the token once, and a small draggable circle appears on the right
edge. It carries a count of pending requests. Click it for three tabs:

- **Approvals** - what is waiting, with Allow and Deny, and a countdown.
- **Processes** - everything `/spawn` started, with Stop buttons.
- **Rules** - the policy in force, read-only.

A guarded request blocks until you answer or the timeout runs out. What happens
then is `FOLDERHOST_APPROVAL_DEFAULT`: `deny` (the default) or `allow`.

Two shortcuts save you clicking the same thing twice:

```bash
# runs without asking
FOLDERHOST_APPROVE_CMDS=^npm run dev,^pytest
# refused outright, never even offered
FOLDERHOST_DENY_CMDS=rm -rf,curl
```

Both are regular expressions matched against the command line. And if you want
only one machine to be able to approve, name it:

```bash
FOLDERHOST_APPROVAL_IPS=203.0.113.7
```

Approvals are **off by default**, so an upgrade never starts blocking scripts
you already have. `FOLDERHOST_UI=0` stops `/ui` being served at all.

Full rules and examples: [docs/PERMISSIONS.md](docs/PERMISSIONS.md).

## Undo

The two things an agent gets wrong permanently are deleting and overwriting.
Both now keep a copy, in `.folderhost` where the file API cannot reach it.

**`/delete` moves, it does not unlink.** The file or folder lands in
`.folderhost/trash/<id>/` with a manifest, and the response tells you the id:

```json
{"path":"src","deleted":true,"trashed":true,"trash_id":"20261213-184233-a1b2c3",
 "bytes":18432,"restore":"POST /restore {\"id\": \"20261213-184233-a1b2c3\"}"}
```

`POST /trash` lists what is there, `POST /restore {"id": ...}` puts it back
(refusing with `409` if something else now lives at that path), and
`POST /purge` is the only route that really destroys. A move is a rename on the
same volume, so a 5 GB folder costs nothing to undo.

**`/write` and `/patch` keep the previous version.** `POST /history {"path":
"src/app.py"}` lists them, `POST /revert {"path": ..., "id": ...}` goes back -
and the revert snapshots what it replaced, so it is undoable too.

```bash
FOLDERHOST_TRASH=1          # 0 = deletes are permanent again
FOLDERHOST_HISTORY=1        # 0 = no previous versions kept
FOLDERHOST_HISTORY_KEEP=10  # versions per path
```

Neither is a backup: same disk, same user, and `/purge` removes them. They make
a mistake survivable, not a disk failure.

## Several agents, one folder

One token means every agent looks the same in the audit log, and `/write`
overwrites whatever the other one just wrote. Two additions fix that.

**Named tokens, with a role.** Each agent gets its own credential *and* its own
ceiling:

```bash
FOLDERHOST_TOKENS=alice:tok-alice-xxxxxxxx:developer,bob:tok-bob-xxxxxxxx:operator
```

| Role | May |
|---|---|
| `viewer` | read, list, search, stat, history, trash |
| `developer` | + write, patch, move, mkdir, exec, spawn, locks |
| `operator` | + delete, restore, purge |
| `owner` | + approve requests, everything |

A two-part entry (`name:token`) is a **developer** — it can build and run, but
not delete. The main `FOLDERHOST_TOKEN` is the `owner`. A route the role cannot
reach answers `403` with `"alice (viewer) cannot write"`, and the refusal is
logged as `scope_denied`.

The audit log carries both `agent` and `role`; the approvals list and
`/processes` show the agent.

**Tokens expire, and can be killed.** `FOLDERHOST_TOKEN_TTL=3600` gives every
token an hour; after that it is refused until the server restarts with a fresh
one. For a single agent you want gone *now*, `POST /revoke {"name": "alice"}`
kills that token and leaves every other one working - no restart, no new URL,
no interrupted build. `POST /tokens` lists what exists, its role and how long
it has left; it never returns a token.

**Advisory locks.** A short lease on a path, so two agents do not build the same
tree at once:

```bash
curl -sS $URL/lock -H "Authorization: Bearer $TOK" \
  -H "Content-Type: application/json" -d '{"path":"src","ttl_s":300,"note":"running tests"}'
```

A lock on a folder covers everything under it, expires on its own
(`FOLDERHOST_LOCK_TTL`, five minutes by default), and makes `/write`, `/delete`
and `/move` answer `423 Locked` for anyone else. The holder is never blocked.
`POST /locks` lists them; the widget has a **Locks** tab that does the same.

**Patch, do not rewrite.** Changing one line should not mean shipping the whole
file back:

```bash
curl -sS $URL/patch -H "Authorization: Bearer $TOK" \
  -H "Content-Type: application/json" \
  -d '{"path":"src/app.py","old":"return a - b","new":"return a + b"}'
```

Text that is not there is a `409`; text that appears twice is a `409` until you
pass `"count": 0` to replace all of them or more context to make it unique. A
patch that matches nothing changes nothing.

**Optimistic writes.** Pass the mtime you last saw and a stale write becomes an
error instead of a silent overwrite:

```json
{"path": "src/app.py", "content": "...", "if_mtime": 1765000000}
```

If the file changed in between, you get `409` with the current mtime and nothing
is written. `if_mtime: 0` means "this file must not exist yet". Two writes inside
one second are invisible to `if_mtime`, so there is `if_mtime_ns` at nanosecond
precision - `POST /read` and `POST /stat` both return `mtime` and `mtime_ns`.

## Safety notes

Read these before you leave an agent running unattended.

- **The token is the whole lock.** Whoever holds the URL and the token has a
  shell on this computer. Keep the pair out of chats, screenshots and issue
  reports; if it has been seen, rotate it: `python -m folderhost token`.
- **The folder is a jail for the API, not for processes.** With
  `FOLDERHOST_SANDBOX=none` - the default on Windows and macOS - a command can
  read your whole profile. Use the Docker image or bubblewrap for anything you
  would not hand a shell to.
- **Nothing secret belongs inside the folder.** `.env` files, SSH keys, cloud
  credentials and browser profiles are all one `POST /read` away from an agent.
- **A quick tunnel URL is public and changes on every restart.** Anyone who
  finds it still needs the token, but prefer a named tunnel with Cloudflare
  Access in front for a second lock.
- **Approvals are off by default.** Turn on `FOLDERHOST_APPROVALS=1` so
  `/spawn` and `/delete` wait for a click; a default-on gate would have blocked
  scripts that already worked.
- **A spawned process is never sandboxed** - not even with bubblewrap - and it
  outlives the request that started it. It shares the server's console, so
  closing that terminal can take it down, and `FOLDERHOST_SPAWN_TTL` is the only
  thing that stops it running for ever.
- **Locks are advisory.** They stop an agent that asks; they do not stop one
  that does not.
- **The spawn log is agent-writable.** It lives inside the folder, so an agent
  can truncate it. `FOLDERHOST_AUDIT_LOG` is the record that is not.
- **Bind to `127.0.0.1`** unless you have TLS and a reason. `FOLDERHOST_HOST`
  set to `0.0.0.0` puts a plaintext shell on your network.
- **Turn it off when you are done.** `Ctrl+C` stops the server, the tunnel and
  every process it spawned. An unattended server with a live token is a
  standing invitation.

## Security model

There are two separate promises here, and only one of them is free.

**Promise A — the API cannot name a path outside the folder.** Always on.
Every path from every route is resolved (symlinks followed) and compared with
the root; violations get `403`. 18 traversal shapes and both symlink directions
are covered by tests.

**Promise B — a shell command cannot touch anything outside the folder.** Needs
a sandbox:

| Mode | A | B | Notes |
|---|---|---|---|
| `FOLDERHOST_SANDBOX=none` | yes | **no** | commands run as you, anywhere |
| `FOLDERHOST_SANDBOX=bwrap` | yes | yes | Linux + `apt install bubblewrap`; default when available |
| Docker image | yes | yes | the container is the jail |
| `FOLDERHOST_REQUIRE_SANDBOX=1` | yes | yes, or it refuses to start | |

`auto` (the default) uses bubblewrap when present and prints a loud warning
when it is not. Ask the server which state you are in:

```bash
curl -s $URL/selftest -H "Authorization: Bearer $TOKEN"
# {"sandbox":"bwrap","confined":true,...}
# {"sandbox":"none","confined":false,"note":"Commands can reach files outside the folder..."}
```

`/selftest` drops a canary file in the host temp directory, tries to read and
write it from inside a command, and lets the host decide the verdict — never the
command's exit code. It tells the truth even when the truth is "not confined".

`FOLDERHOST_SANDBOX_NET=0` also cuts network egress from sandboxed commands
(then `pip install` and `git fetch` stop working).

The full threat model, the eight defects the audit found and their fixes, and
the residual risks are in **[SECURITY.md](SECURITY.md)**. The short version:

- **Fixed and tested:** a `/search` symlink escape that read files outside the
  jail, `CF-Connecting-IP` spoofing that defeated the lockout, a hung request
  after a timeout, unbounded request bodies, public `/docs`, and a symlink-swap
  race on file opens.
- **Still true:** with `sandbox=none` a command can `cat ~/.ssh/id_rsa`. The
  jail bounds the API, not the shell. Install bubblewrap or use Docker.
- **Not hermetic even with bwrap:** `/etc` is read-only visible and the network
  is shared by default.

`folderhost` is a personal tool, not a multi-tenant service. One user, one
folder, one token.

## Configuration

Everything is an environment variable (or a CLI flag for `--root`, `--token`,
`--host`, `--port`).

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERHOST_ROOT` | *required* | the only folder the API may touch |
| `FOLDERHOST_TOKEN` | *required* | shared secret, min 12 chars, use 32+ |
| `FOLDERHOST_HOST` | `127.0.0.1` | bind address |
| `FOLDERHOST_PORT` | `8787` | bind port |
| `FOLDERHOST_SANDBOX` | `auto` | `auto`, `none` or `bwrap` |
| `FOLDERHOST_SANDBOX_NET` | `1` | give sandboxed commands network access |
| `FOLDERHOST_REQUIRE_SANDBOX` | `0` | refuse to start when no sandbox is available |
| `FOLDERHOST_TRUST_PROXY` | `0` | trust `CF-Connecting-IP` from any peer (loopback always trusted) |
| `FOLDERHOST_DOCS` | `0` | serve `/docs` and `/openapi.json` |
| `FOLDERHOST_DEFAULT_TIMEOUT` | `60` | seconds per command when the caller omits it |
| `FOLDERHOST_MAX_TIMEOUT` | `300` | hard ceiling per command |
| `FOLDERHOST_MAX_OUTPUT` | `262144` | bytes kept per stream |
| `FOLDERHOST_MAX_READ` | `2097152` | bytes per `/read` |
| `FOLDERHOST_MAX_FILE_WRITE` | `8388608` | bytes per `/write` |
| `FOLDERHOST_MAX_CONCURRENCY` | `2` | parallel commands |
| `FOLDERHOST_MAX_LIST_FILES` | `20000` | entries a `/list` walk may collect |
| `FOLDERHOST_MAX_SEARCH_FILES` | `5000` | files a `/search` may open |
| `FOLDERHOST_SEARCH_BUDGET_S` | `15` | wall-clock budget for `/search` |
| `FOLDERHOST_ALLOW_DELETE` | `1` | set `0` to disable `/delete` |
| `FOLDERHOST_SECURITY_HEADERS` | `1` | send HSTS / nosniff / frame-deny / CSP |
| `FOLDERHOST_ALLOW_IPS` | unset | IP or CIDR allowlist; empty means anyone with the token |
| `FOLDERHOST_ALLOW_SPAWN` | `0` | set `1` to allow `/spawn` |
| `FOLDERHOST_MAX_PROCESSES` | `5` | spawns that may run at once |
| `FOLDERHOST_SPAWN_TTL` | `3600` | seconds before a spawn is reaped; `0` disables |
| `FOLDERHOST_SPAWN_LOG_BYTES` | `1048576` | cap on one spawn log, and on one `/logs` read |
| `FOLDERHOST_APPROVALS` | `0` | set `1` to gate the risky routes behind a click |
| `FOLDERHOST_APPROVE_ROUTES` | `spawn,delete` | which routes wait for approval |
| `FOLDERHOST_APPROVAL_TIMEOUT` | `120` | seconds a request waits for a click |
| `FOLDERHOST_APPROVAL_DEFAULT` | `deny` | what happens when nobody clicks |
| `FOLDERHOST_APPROVE_CMDS` | unset | regexes that skip the wait |
| `FOLDERHOST_DENY_CMDS` | unset | regexes refused outright |
| `FOLDERHOST_APPROVAL_IPS` | unset | who may click; empty means any token holder |
| `FOLDERHOST_UI` | `1` | serve the widget at `/ui` |
| `FOLDERHOST_TOKENS` | unset | `name:token` pairs, one per agent |
| `FOLDERHOST_TOKEN_TTL` | `0` | seconds a token lives; `0` means until restart |
| `FOLDERHOST_JOBS` | `1` | the job queue at `/jobs` |
| `FOLDERHOST_JOB_LEASE` | `300` | default lease on a claimed job |
| `FOLDERHOST_MAX_PER_AGENT` | `0` | concurrent `/exec` per agent; `0` means no limit |
| `FOLDERHOST_MIN_FREE_MB` | `0` | refuse writes and spawns below this much free disk |
| `FOLDERHOST_PROFILE` | `personal` | `personal`, `shared` or `hardened` — see docs/PRODUCTION.md |
| `FOLDERHOST_ALLOW_ELEVATED` | `0` | personal profile: allow running as root/Administrator |
| `FOLDERHOST_UPLOADS` | `1` | resumable uploads at `/uploads` |
| `FOLDERHOST_UPLOAD_TTL` | `86400` | seconds an abandoned upload survives |
| `FOLDERHOST_BROWSER` | detected | path to Edge/Chrome for screenshots; reported in `/info` |
| `FOLDERHOST_OAUTH_REDIRECT_URIS` | unset | PKCE clients; enables `/oauth/authorize` |
| `FOLDERHOST_OAUTH_CODE_TTL` | `60` | seconds an authorisation code lives |
| `FOLDERHOST_MCP_CALL_TIMEOUT` | `120` | seconds an MCP tool call may take |
| `FOLDERHOST_MCP_CANCEL_TTL` | `300` | how long a cancelled request id is remembered |
| `FOLDERHOST_BACKUP_KEEP` | `5` | backups kept per workspace |
| `FOLDERHOST_PLUGINS` | unset | JSON file declaring extra tools |
| `FOLDERHOST_PUBLIC_URL` | unset | the issuer advertised in the OAuth metadata |
| `FOLDERHOST_LOCKS` | `1` | enable `/lock`, `/unlock`, `/locks` |
| `FOLDERHOST_WORKSPACES` | unset | path to a `workspaces.json`; unset means the single root |
| `FOLDERHOST_MCP` | `1` | serve MCP over HTTP at `POST /mcp` |
| `FOLDERHOST_OAUTH_CLIENTS` | unset | `id:secret[:role]` for `/oauth/token` |
| `FOLDERHOST_OAUTH_TTL` | `3600` | seconds an issued OAuth token lives |
| `FOLDERHOST_LOCK_TTL` | `300` | default lease length in seconds |
| `FOLDERHOST_TRASH` | `1` | `/delete` moves to `.folderhost/trash` instead of unlinking |
| `FOLDERHOST_HISTORY` | `1` | keep the previous contents of an overwritten file |
| `FOLDERHOST_HISTORY_KEEP` | `10` | versions kept per path |
| `FOLDERHOST_AUDIT_LOG` | unset | JSONL file, one line per action |
| `FOLDERHOST_AUDIT_MAX_BYTES` | `10485760` | rotate the audit log past this size |
| `FOLDERHOST_SHELL` | `bash` | shell used for `cmd` |

CLI:

```bash
python -m folderhost token     # generate a token
python -m folderhost check     # validate config and print it
python -m folderhost serve     # run the API
```

## Layout

```
folderhost/
├── folderhost/
│   ├── api.py          routes, auth dependency, audit, throttle
│   ├── security.py     path jail + constant-time token check
│   ├── executor.py     process runner: timeout, output cap, bwrap
│   ├── config.py       env/flag configuration
│   ├── launcher.py     `up`: .env + server + tunnel + handover + live test
│   ├── doctor.py       `doctor`: redacted health report, safe to paste
│   ├── envfile.py      tiny .env reader/writer
│   └── __main__.py     CLI
├── start.cmd            double-click launcher (Windows)
├── start.sh, start.ps1  the same for Linux/macOS and PowerShell
├── mcp_server.py       MCP (stdio) bridge for Claude Desktop / Cursor
├── ai-tools.json       OpenAI function-calling schema
├── examples/client.py  tiny Python client
├── deploy/             systemd unit, cloudflared config, setup scripts
├── tests/
│   ├── test_api.py       the happy paths, 20 tests
│   ├── test_security.py  attack vectors, 100 tests
│   └── test_launcher.py  .env, tunnel scrape, handover, doctor, cloudflared discovery, rotate, tunnel filter, share, live check, page writer, demo, token handling, 58 tests
├── SECURITY.md         threat model + audit report
├── Dockerfile, docker-compose.yml
└── docs/               API.md, AI-CLIENT.md
```

## Design notes

- **Why a plain shell instead of a typed tool set?** Because "run my tests" and
  "install this package" and "check the GPU" are all one thing: a command. The
  typed file routes exist so the agent does not have to `cat` and `sed` its way
  through edits.
- **Why `127.0.0.1` by default?** A tunnel is an outbound connection; you never
  need to open a port on your router. Binding publicly is the mistake that
  turns this into an open shell.
- **Why cap output?** A model cannot read 400 MB of build log, and neither can
  the tunnel. Truncation is explicit in the response.
- **Why kill the process group?** `bash -lc "npm test"` spawns children; killing
  only the shell leaves them running.

## License

MIT — see [LICENSE](LICENSE).
