# folderbox

**Give a remote AI a terminal on your own machine — locked to one folder, behind one password.**

`folderbox` is a small self-hosted HTTP API that exposes exactly one folder on
your PC: run commands in it, read and write files in it, list it, search it.
It binds to `127.0.0.1` and is meant to be published through a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-tunnel/), so
you hand your agent a URL and a token and nothing else.

```
your AI agent ──HTTPS──> cloudflared ──> 127.0.0.1:8787 ──> folderbox ──> ~/box
                                                        (token + path jail)
```

Commands run as your user, so they use your CPU, RAM, GPU and disk: real
builds, real tests, real `pip install`. That is the point — and that is also
the risk. Read [Security model](#security-model) before you expose it.

---

## Features

- **One folder, enforced.** Every path is resolved (symlinks included) and must
  stay inside `FOLDERBOX_ROOT`; anything else is `403`.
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
- **Three isolation levels.** plain process → `bubblewrap` (Linux) → Docker.
- **Works with any agent.** Plain REST + OpenAPI at `/docs`, an OpenAI
  function-calling schema in `ai-tools.json`, and an MCP server for Claude
  Desktop / Cursor.

## Quick start

### Linux / macOS

```bash
git clone https://github.com/chaudharyvivek1/folderbox.git
cd folderbox
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m folderbox token                 # prints a token, copy it
export FOLDERBOX_ROOT="$HOME/box"         # the only folder exposed
export FOLDERBOX_TOKEN="paste-the-token"
mkdir -p "$FOLDERBOX_ROOT"
python -m folderbox serve
```

### Windows (PowerShell)

```powershell
git clone https://github.com/chaudharyvivek1/folderbox.git
cd folderbox
.\deploy\start-windows.ps1 -Box "D:\work\box"
```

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
  -H "Authorization: Bearer $FOLDERBOX_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"cmd": "pwd && ls -la"}'
```

Or run the test suite: `pip install -r requirements-dev.txt && pytest -q`
(20 tests, including jail-escape and timeout cases).

## What you hand the AI

```
URL    https://your-tunnel.trycloudflare.com
TOKEN  your FOLDERBOX_TOKEN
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

Full request/response shapes: [docs/API.md](docs/API.md). Live Swagger at
`/docs`.

## Security model

Be clear-eyed about what this does and does not do.

**What is enforced**

| Threat | Handled |
|---|---|
| Reading or writing outside the folder through the API | Yes — path jail, symlinks resolved, `403` |
| Symlink inside the folder pointing outside | Yes — rejected |
| Anyone on the internet without the token | Yes — 401, IP lockout after 10 failures |
| Runaway command hogging the machine | Partly — per-command timeout, output cap, concurrency cap |
| Your shell's env vars leaking to the agent | Yes — whitelist only |

**What is *not* enforced with `FOLDERBOX_SANDBOX=none`**

A shell command can still do anything your user account can: `cat ~/.ssh/id_rsa`,
`curl` a file out, read `~/.bash_history`. The jail bounds the *API*, not the
*shell*. If you are exposing this to the internet, use one of:

```bash
# Linux: real filesystem sandbox per command
sudo apt install bubblewrap
export FOLDERBOX_SANDBOX=bwrap    # folder writable, system read-only, empty /tmp
```

```bash
# Anywhere Docker runs: the container is the jail
echo "FOLDERBOX_TOKEN=$FOLDERBOX_TOKEN" > .env
echo "FOLDERBOX_ROOT=$HOME/box"       >> .env
docker compose up -d
```

Checklist before you open the tunnel:

1. `FOLDERBOX_TOKEN` is at least 32 random characters (`python -m folderbox token`).
2. `FOLDERBOX_HOST` stays `127.0.0.1` — only cloudflared talks to it.
3. The root folder contains nothing you would mind leaking; move `.ssh`,
   `.env` files and API keys out of it.
4. `FOLDERBOX_AUDIT_LOG` is set, and you actually read it.
5. Cloudflare Access (Zero Trust) in front of the hostname if you want a second
   login on top of the token.
6. Rotate the token (restart with a new one) when you are done with a session.

`folderbox` is a personal tool, not a multi-tenant service. One user, one
folder, one token.

## Configuration

Everything is an environment variable (or a CLI flag for `--root`, `--token`,
`--host`, `--port`).

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERBOX_ROOT` | *required* | the only folder the API may touch |
| `FOLDERBOX_TOKEN` | *required* | shared secret, min 12 chars, use 32+ |
| `FOLDERBOX_HOST` | `127.0.0.1` | bind address |
| `FOLDERBOX_PORT` | `8787` | bind port |
| `FOLDERBOX_SANDBOX` | `none` | `none` or `bwrap` |
| `FOLDERBOX_DEFAULT_TIMEOUT` | `60` | seconds per command when the caller omits it |
| `FOLDERBOX_MAX_TIMEOUT` | `300` | hard ceiling per command |
| `FOLDERBOX_MAX_OUTPUT` | `262144` | bytes kept per stream |
| `FOLDERBOX_MAX_READ` | `2097152` | bytes per `/read` |
| `FOLDERBOX_MAX_FILE_WRITE` | `8388608` | bytes per `/write` |
| `FOLDERBOX_MAX_CONCURRENCY` | `2` | parallel commands |
| `FOLDERBOX_ALLOW_DELETE` | `1` | set `0` to disable `/delete` |
| `FOLDERBOX_AUDIT_LOG` | unset | JSONL file, one line per action |
| `FOLDERBOX_SHELL` | `bash` | shell used for `cmd` |

CLI:

```bash
python -m folderbox token     # generate a token
python -m folderbox check     # validate config and print it
python -m folderbox serve     # run the API
```

## Layout

```
folderbox/
├── folderbox/
│   ├── api.py          routes, auth dependency, audit, throttle
│   ├── security.py     path jail + constant-time token check
│   ├── executor.py     process runner: timeout, output cap, bwrap
│   ├── config.py       env/flag configuration
│   └── __main__.py     CLI
├── mcp_server.py       MCP (stdio) bridge for Claude Desktop / Cursor
├── ai-tools.json       OpenAI function-calling schema
├── examples/client.py  tiny Python client
├── deploy/             systemd unit, cloudflared config, setup scripts
├── tests/test_api.py   20 tests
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
