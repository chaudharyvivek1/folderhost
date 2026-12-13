# Plugging an AI into folderhost

You give the AI two things and nothing else:

```
URL    https://your-tunnel.trycloudflare.com
TOKEN  the value of FOLDERHOST_TOKEN
```

The token is the password. Anyone with both can run commands on that machine,
inside that folder.

---

## 1. Give it the tools (OpenAI / compatible function calling)

`ai-tools.json` in the repo root is ready to paste into the `tools` array:

```python
import json, openai
from examples.client import Folderhost

box = Folderhost(url="https://...", token="...")
tools = json.load(open("ai-tools.json"))["tools"]

route = {"run_command": box.run, "read_file": box.read, "write_file": box.write,
         "list_files": box.ls, "search_files": box.grep, "server_info": box.info}

client = openai.OpenAI()
messages = [{"role": "user", "content": "run the tests and fix what fails"}]
while True:
    reply = client.chat.completions.create(
        model="gpt-4o", messages=messages, tools=tools).choices[0].message
    messages.append(reply)
    if not reply.tool_calls:
        print(reply.content); break
    for call in reply.tool_calls:
        args = json.loads(call.function.arguments or "{}")
        try:
            result = route[call.function.name](**args)
        except Exception as exc:
            result = {"error": str(exc)}
        messages.append({"role": "tool", "tool_call_id": call.id,
                         "content": json.dumps(result)[:100_000]})
```

## 2. Or use MCP (Claude Desktop, Cursor, Continue, ...)

`mcp_server.py` speaks MCP over stdio and forwards to the HTTP API.
In the client's config file:

```json
{
  "mcpServers": {
    "folderhost": {
      "command": "python",
      "args": ["/absolute/path/to/folderhost/mcp_server.py"],
      "env": {
        "FOLDERHOST_URL": "https://your-tunnel.trycloudflare.com",
        "FOLDERHOST_TOKEN": "your-token"
      }
    }
  }
}
```

It exposes `run_command`, `read_file`, `write_file`, `list_files`,
`search_files` and `server_info`.

## 3. Or just curl

```bash
export BOX=https://your-tunnel.trycloudflare.com
export TOKEN=your-token

curl -s $BOX/exec -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"cmd": "pytest -q"}'
```

---

## A system prompt that keeps the agent inside the box

```
You have terminal access to one folder on my machine through the folderhost API.
- Work only through run_command / read_file / write_file / list_files / search_files.
- Every path is relative to the folder root. Never try absolute paths, `..`,
  or the parent directories; the server will refuse them.
- Read before you write: list_files, then read_file, then change things.
- Run tests after every change and paste the failing output.
- Long jobs: pass a timeout and expect at most a few minutes per command.
- Never print the token or send files anywhere outside the machine.
```

## Windows and macOS hosts

`cmd` runs through the host shell: `bash -lc` on Linux/macOS, `cmd.exe` on
Windows. Tell the agent which one it has — `/info` returns `platform`, and a
command written for bash fails on Windows and the other way round.

| Task | bash | cmd.exe |
|---|---|---|
| list | `ls -la` | `dir` |
| show file | `cat a.txt` | `type a.txt` |
| env var | `$HOME` | `%USERPROFILE%` |
| chain | `a && b` | `a && b` (cmd) / `a; b` (PowerShell) |

Only Linux gets `FOLDERHOST_SANDBOX=bwrap`. On Windows and macOS the honest
answer from `/selftest` is `"confined": false` unless you run the Docker image
or WSL2.

## Limits worth telling the agent about

| Limit | Default | Where |
|---|---|---|
| Per-command timeout | 60 s (max 300 s) | `FOLDERHOST_DEFAULT_TIMEOUT` / `FOLDERHOST_MAX_TIMEOUT` |
| Output kept per stream | 256 KB | `FOLDERHOST_MAX_OUTPUT` |
| File read | 2 MB | `FOLDERHOST_MAX_READ` |
| File write | 8 MB | `FOLDERHOST_MAX_FILE_WRITE` |
| Parallel commands | 2 | `FOLDERHOST_MAX_CONCURRENCY` |
| Spawned processes | 5, reaped after 1 h | `FOLDERHOST_MAX_PROCESSES` / `FOLDERHOST_SPAWN_TTL` |
| Spawn log kept | 1 MB | `FOLDERHOST_SPAWN_LOG_BYTES` |
| Output kept per stream | 256 KB, head **and** tail | `FOLDERHOST_MAX_OUTPUT` |
| Lock lease | 300 s | `FOLDERHOST_LOCK_TTL` |

Two habits that save an agent from itself:

- **`stat_path` before `write_file` or `patch_file`.** Pass the `mtime_ns` back
  as `if_mtime_ns`; a `409` means somebody else edited the file and your copy is
  stale. Retrying with fresh content is cheap, losing their edit is not.
- **`lock_path` around anything long.** `npm install`, a build, a migration: take
  a lease first, release it when done. Another agent that respects locks will
  wait or come back, instead of both of you writing the same tree.

For a single file bigger than 8 MB, write it in base64 chunks with
`append: true`, or have the command download it itself.
