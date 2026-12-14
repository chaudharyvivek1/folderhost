# Developer tools

`/exec` can already run anything, so this layer is not a shell by another name.
It is a **closed catalogue** of ten commands, each a fixed argv list built from
named arguments and run without a shell.

```
POST /tools   {}                       the catalogue, with availability
POST /tool    {"name": "git.status"}   run one
```

## The catalogue

| Tool | Kind | What it does |
|---|---|---|
| `git.status` | read | branch and working-tree changes |
| `git.diff` | read | uncommitted changes, `staged` or one `path` |
| `git.log` | read | recent commits, one line each |
| `git.branches` | read | local branches with upstream and last commit |
| `git.show` | read | one revision, with its diffstat |
| `git.pull` | **mutate** | fast-forward pull |
| `ports` | read | listening TCP sockets |
| `docker.ps` | read | running containers, one JSON object per line |
| `pm2.list` | read | PM2 processes as JSON |
| `systemd.units` | read | loaded systemd services |

A tool whose binary is missing is listed as `available: false` with the reason,
so a client sees "docker is not installed" rather than an empty list that looks
like a bug.

## Why there is no `docker.restart`

Because restarting a container, a systemd unit or a PM2 process is an
administrative action on somebody's production machine, and folderhost's answer
to "who may run that" is still the open question from the Phase 1 audit: the
shell has the rights of the user account, and the API has no way to give it
fewer.

The read tools answer the questions an agent actually asks — *what changed, is
it running, which port is it on, is the service up* — without adding a second
way to break the box. When folderhost runs as an unprivileged account with
`sudo` rules for exactly these units, the mutating half can be added safely.
Until then it stays out, and this paragraph is why.

## What the safety looks like

- **No shell, ever.** `subprocess.run(argv, shell=False)`. A path called
  `a;b.txt` is one argument, not two commands.
- **Refs are checked before git sees them.** A revision that starts with `-`, or
  contains a space or tab, is refused — otherwise `--upload-pack=…` is an
  argument injection into `git show`.
- **A timeout per tool**, 20 seconds (120 for `git.pull`), reported as
  `timed_out` rather than hanging the request.
- **The argv that ran is in the response.** A surprising result is explainable
  without guessing.

## Capabilities and approval

| | Needs |
|---|---|
| `POST /tools` | `read` |
| a read tool | `read` |
| a mutating tool | `exec`, **and** the approval gate |

`tool` is in the default `FOLDERHOST_APPROVE_ROUTES`, so `git.pull` waits for a
click in the widget unless the operator removes it. A `viewer` cannot reach it at
all; a `developer` can, after the click.

## Reading the output

`git.*` returns text, exactly as git prints it. `ports` adds a parsed `sockets`
list beside the raw output. `docker.ps` and `pm2.list` add `items`, one parsed
object per line. When parsing fails the raw text is still there — the parsed
form is a convenience, never the only copy.


## Screenshots

`POST /info` answers with the browser to drive, so an agent does not have to
guess a path:

```json
{"browser": {"path": "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
             "source": "detected", "usable": true}}
```

Set `FOLDERHOST_BROWSER` to choose a different one. A wrong path stays visible
as `usable: false` with a hint, rather than being silently replaced.

```bash
curl -sS $URL/exec -H "Authorization: Bearer $TOK" -d '{
  "cmd": "\"C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe\" \
          --headless=new --disable-gpu --hide-scrollbars --window-size=1440,900 \
          --virtual-time-budget=4000 --screenshot=D:\\box\\shot.png http://127.0.0.1:3000/",
  "timeout": 60}'
```

Four things that cost an afternoon if you learn them the hard way:

- **`--headless=new`**, not `--headless`. The old mode renders fonts badly and
  some CSS never applies.
- **Absolute paths.** Chrome resolves `--screenshot` and `--user-data-dir`
  against its *own* working directory, not the `cwd` you passed to `/exec`.
- **`--virtual-time-budget`** gives the page time to paint without a `sleep`.
- **Write the PNG somewhere the API can read**, then fetch it with
  `POST /read` and `encoding: "base64"` — `.folderhost-tmp` is refused by
  `/read` on purpose, so a screenshot there cannot be collected.
