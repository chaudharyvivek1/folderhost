#!/usr/bin/env python3
"""Optional: expose folderhost as a Model Context Protocol (stdio) server.

Lets MCP clients (Claude Desktop, Cursor, Continue, ...) use your PC through
the folderhost API.  Zero dependencies - standard library only.

Add to your MCP client config, e.g. claude_desktop_config.json:

    {
      "mcpServers": {
        "folderhost": {
          "command": "python",
          "args": ["/path/to/folderhost/mcp_server.py"],
          "env": {
            "FOLDERHOST_URL": "https://your-tunnel.trycloudflare.com",
            "FOLDERHOST_TOKEN": "your-token"
          }
        }
      }
    }
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

URL = (os.environ.get("FOLDERHOST_URL") or "http://127.0.0.1:8787").rstrip("/")
TOKEN = os.environ.get("FOLDERHOST_TOKEN") or ""
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "run_command",
        "description": (
            "Run a shell command on the user's machine, inside the shared folder. "
            "Use it to run tests, build, install packages, start scripts. "
            "Returns exit_code, stdout and stderr."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Shell command line."},
                "cwd": {"type": "string", "description": "Working dir, relative to the folder."},
                "timeout": {"type": "integer", "description": "Seconds (server clamps it)."},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file inside the shared folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer"},
                "max_bytes": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file inside the shared folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_files",
        "description": "List files and directories inside the shared folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "depth": {"type": "integer", "description": "1-8, default 1"},
            },
            "required": [],
        },
    },
    {
        "name": "search_files",
        "description": "Search file contents inside the shared folder (grep-like).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
                "glob": {"type": "string"},
                "regex": {"type": "boolean"},
                "max_results": {"type": "integer"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "server_info",
        "description": "CPU, disk, platform and limits of the machine serving the folder.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "patch_file",
        "description": ("Replace exact text inside a file without resending the whole "
                        "thing. Refuses to guess: 409 when the text is absent or present "
                        "more often than count allows."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "Exact text to find."},
                "new": {"type": "string", "description": "What to put in its place."},
                "count": {"type": "integer", "description": "Occurrences to replace; 0 for all."},
                "if_mtime_ns": {"type": "integer", "description": "Optimistic check."},
            },
            "required": ["path", "old"],
        },
    },
    {
        "name": "stat_path",
        "description": ("Size, mtime and type of a path without reading its contents. "
                        "Use mtime_ns with patch_file or write_file."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "lock_path",
        "description": ("Take a short lease on a path so another agent does not build "
                        "the same tree at once. A folder lock covers everything under it."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "ttl_s": {"type": "integer"},
                "note": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "unlock_path",
        "description": "Release a lock you hold. released:false means it belongs to somebody else.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_trash",
        "description": ("What /delete has removed, with the id needed to restore it, "
                        "and how much space the trash holds."),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "restore_path",
        "description": ("Put a deleted file or folder back where it came from. 409 if "
                        "something now lives there unless overwrite is true."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Trash id from list_trash."},
                "overwrite": {"type": "boolean"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "list_history",
        "description": "The previous versions of a file that /write or /patch replaced.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "revert_path",
        "description": ("Put a file back to a previous version. The revert is itself "
                        "snapshotted, so it can be undone."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "id": {"type": "string", "description": "Version id from list_history."},
            },
            "required": ["path", "id"],
        },
    },
    {
        "name": "list_running",
        "description": ("Commands executing right now. Check before starting a long "
                        "build: two already running and the API answers 429."),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "spawn_process",
        "description": ("Start a command that must keep running - a dev server, a watcher, "
                        "a queue worker. Returns at once with an id; output goes to a log "
                        "file. Only works when FOLDERHOST_ALLOW_SPAWN=1."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Full command line, run through the shell."},
                "cwd": {"type": "string", "description": "Relative to the folder root. Default '.'."},
                "name": {"type": "string", "description": "Short label. Defaults to the first word of cmd."},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "list_processes",
        "description": "List spawned processes with pid, running state, exit code, age and TTL.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "kill_process",
        "description": "Stop a spawned process by id, waiting five seconds before forcing it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "The id returned by spawn_process."},
                "force": {"type": "boolean", "description": "Skip the grace period. Default false."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "read_process_logs",
        "description": ("Read the output of a spawned process. The log is capped, so ask for "
                        "a tail rather than the whole file."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "The id returned by spawn_process."},
                "max_bytes": {"type": "integer", "description": "Bytes to return."},
                "tail": {"type": "boolean", "description": "End of the log rather than the start. Default true."},
            },
            "required": ["id"],
        },
    },
]

ROUTES = {
    "run_command": "/exec",
    "read_file": "/read",
    "write_file": "/write",
    "list_files": "/list",
    "search_files": "/search",
    "server_info": "/info",
    "patch_file": "/patch",
    "stat_path": "/stat",
    "lock_path": "/lock",
    "unlock_path": "/unlock",
    "list_trash": "/trash",
    "restore_path": "/restore",
    "list_history": "/history",
    "revert_path": "/revert",
    "list_running": "/running",
    "spawn_process": "/spawn",
    "list_processes": "/processes",
    "kill_process": "/kill",
    "read_process_logs": "/logs",
}


def call_api(route: str, payload: dict) -> dict:
    if not TOKEN:
        raise RuntimeError("FOLDERHOST_TOKEN is not set in this MCP server's environment")
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        URL + route,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} from folderhost: {body}") from exc


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")

    if method == "initialize":
        return _ok(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "folderhost", "version": "1.7.0"},
        })
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return _ok(msg_id, {})
    if method == "tools/list":
        return _ok(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        route = ROUTES.get(name)
        if not route:
            return _err(msg_id, -32602, f"unknown tool: {name}")
        try:
            result = call_api(route, args)
        except Exception as exc:  # noqa: BLE001
            return _ok(msg_id, {"content": [{"type": "text", "text": f"Error: {exc}"}],
                                "isError": True})
        return _ok(msg_id, {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]})
    if msg_id is None:
        return None
    return _err(msg_id, -32601, f"method not found: {method}")


def _ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
