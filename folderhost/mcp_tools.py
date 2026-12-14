"""The MCP tool table, in one place.

Both transports import this: the stdio bridge at ``mcp_server.py`` and the
Streamable HTTP endpoint at ``POST /mcp``.  Two copies of a tool list drift;
one copy cannot.

Standard library only, and no imports from the rest of the package, so the
stdio server stays runnable without FastAPI installed.
"""

from __future__ import annotations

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


# --------------------------------------------------------------------------- #
# the routes added after the first nineteen tools.  Appended rather than
# rewritten so the hand-written descriptions above stay hand-written.
# --------------------------------------------------------------------------- #
_EXTRA = [
    ("list_workspaces", "/workspaces",
     "Which folders this instance serves, their roles and which one is current.",
     {}, []),
    ("job_add", "/jobs",
     "Put work in the queue. It survives a restart and any agent can claim it.",
     {"title": {"type": "string"}, "payload": {"type": "object"}}, ["title"]),
    ("job_list", "/jobs/list",
     "Everything in the queue with counts per state.", {}, []),
    ("job_claim", "/jobs/claim",
     "Take exactly one queued job, under a lease in seconds.",
     {"lease_s": {"type": "integer"}}, []),
    ("job_complete", "/jobs/complete",
     "Finish a job you claimed, with a result.",
     {"id": {"type": "string"}, "result": {}}, ["id"]),
    ("job_fail", "/jobs/fail",
     "Record why a job failed. retry=true puts it back in the queue.",
     {"id": {"type": "string"}, "error": {"type": "string"},
      "retry": {"type": "boolean"}}, ["id"]),
    ("job_release", "/jobs/release",
     "Hand a claimed job back without recording a failure.",
     {"id": {"type": "string"}}, ["id"]),
    ("list_tools", "/tools",
     "The closed catalogue of developer tools: git, ports, docker, services, plugins.",
     {}, []),
    ("run_tool", "/tool",
     "Run one tool from the catalogue. A mutating tool waits for approval.",
     {"name": {"type": "string"}, "args": {"type": "object"}}, ["name"]),
    ("list_tokens", "/tokens",
     "Who holds a credential, their role and how long it has left. Never a token.",
     {}, []),
    ("revoke_token", "/revoke",
     "Kill one token now, without a restart. Owner only.",
     {"name": {"type": "string"}}, ["name"]),
    ("read_audit", "/audit",
     "The tail of the audit log, newest last. Owner only.",
     {"lines": {"type": "integer"}, "action": {"type": "string"}}, []),
    ("list_orphans", "/orphans",
     "Processes that were running before the last stop, and whether they still are.",
     {}, []),
    ("make_backup", "/backup",
     "Write a tar.gz of the workspace, skipping .git, node_modules and .folderhost.",
     {}, []),
    ("list_backups", "/backups",
     "Backups on disk for this workspace, newest first.", {}, []),
    ("disk_quota", "/quota",
     "Free space against the configured floor.", {}, []),
]

for _name, _route, _summary, _props, _required in _EXTRA:
    TOOLS.append({
        "name": _name,
        "description": _summary,
        "inputSchema": {"type": "object", "properties": _props,
                        "required": _required},
    })
    ROUTES[_name] = _route
