# folderhost

**Give a remote AI a terminal on your own machine — locked to one folder, behind one password.**

`folderhost` is a small self-hosted HTTP API that exposes exactly one folder on
your PC: run commands in it, read and write files in it, list it, search it.
It binds to `127.0.0.1` and is meant to be published through a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-tunnel/), so
you hand your agent a URL and a token and nothing else.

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
- **Audit log.** One JSON line per action: who, what, exit code, duration.
- **Three isolation levels.** plain process → `bubblewrap` (Linux) → Docker, with
  `/selftest` to prove which one you are actually running.
- **Works with any agent.** Plain REST + OpenAPI at `/docs`, an OpenAI
  function-calling schema in `ai-tools.json`, and an MCP server for Claude
  Desktop / Cursor.

## Quick start

### Linux / macOS

```bash
git clone https://github.com/chaudharyvivek1/folderhost.git
cd folderhost
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m folderhost token                 # prints a token, copy it
export FOLDERHOST_ROOT="$HOME/box"         # the only folder exposed
export FOLDERHOST_TOKEN="paste-the-token"
mkdir -p "$FOLDERHOST_ROOT"
python -m folderhost serve
```

### Windows (PowerShell)

```powershell
git clone https://github.com/chaudharyvivek1/folderhost.git
cd folderhost
.\deploy\start-windows.ps1 -Box "D:\work\box"
```

Windows notes:

- PowerShell 5.1 does **not** support `&&`. Use `;` or run the commands one per
  line.
- Use `python -m pytest` and `python -m folderhost`, not the bare `pytest` /
  `folderhost` scripts.
- Commands sent to `/exec` run through **cmd.exe**, so a command is Windows
  syntax (`dir`, `type`, `%VAR%`), not `bash`. The agent gets the platform in
  `/info`, and `ai-tools.json` tells it to match the shell.
- `bwrap` is Linux-only: on Windows `FOLDERHOST_SANDBOX=auto` resolves to
  `none` and `/selftest` reports `"confined": false`. For a real jail use the
  Docker compose file or run the server inside WSL2.

### Expose it

```bash
# quick tunnel: random https://xxx.trycloudflare.com URL, dies with the process
cloudflared tunnel --url http://127.0.0.1:8787
```

For a stable hostname on your own domain, see
`deploy/cloudflared-config.yml.example`.

### Try it

```bash
curl -s http://127.0.0.1:8787/exec \
  -H "Authorization: Bearer $FOLDERHOST_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"cmd": "pwd && ls -la"}'
```

Or run the test suite:

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

120 tests: 18 traversal shapes, symlink escapes in both directions, token
spoofing, timeouts, output caps; one is skipped when bubblewrap is absent.

> Use `python -m pytest`, not bare `pytest` — on Windows the pytest script lands
> in a Scripts directory that is often not on PATH.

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
| `POST` | `/exec` | run a shell command |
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
│   └── __main__.py     CLI
├── mcp_server.py       MCP (stdio) bridge for Claude Desktop / Cursor
├── ai-tools.json       OpenAI function-calling schema
├── examples/client.py  tiny Python client
├── deploy/             systemd unit, cloudflared config, setup scripts
├── tests/
│   ├── test_api.py       the happy paths, 20 tests
│   └── test_security.py  attack vectors, 100 tests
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
