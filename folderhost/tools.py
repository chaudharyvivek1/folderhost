"""Read-mostly developer tools: git, ports, containers, services.

The point of this module is what it *refuses* to be. A general shell already
exists at ``/exec``; giving the API a second, prettier way to run arbitrary
commands would add surface without adding safety. So every tool here is a fixed
argv list, built from named arguments, run without a shell.

That has three consequences worth stating:

* **No shell, no injection.** A branch called ``main; rm -rf /`` is passed as one
  argument to ``git``, which rejects it. Nothing here concatenates a string and
  hands it to ``/bin/sh``.
* **Nothing runs that was not written here.** There is no "tool" that takes a
  command. The catalogue is closed.
* **Mutating tools are few and named.** ``git.pull`` is the only one today, it
  requires the ``exec`` capability and an approval click, and it is deliberately
  the only one: ``docker``, ``systemctl`` and ``pm2`` can restart production, and
  that decision belongs behind an installer that runs folderhost as an
  unprivileged account, not behind a route.

A tool whose binary is missing is reported as unavailable with the reason, so a
client sees "docker is not installed" instead of an empty list that looks like a
bug.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Tool:
    name: str
    summary: str
    kind: str            # "read" or "mutate"
    binary: str          # the executable that must exist
    build: object        # (args: dict) -> list[str]
    timeout: int = 20


def _git_status(args: dict) -> list[str]:
    return ["git", "status", "--porcelain=v1", "--branch"]


def _git_diff(args: dict) -> list[str]:
    argv = ["git", "diff", "--no-color"]
    if args.get("staged"):
        argv.append("--cached")
    if args.get("path"):
        argv += ["--", str(args["path"])]
    return argv


def _git_log(args: dict) -> list[str]:
    count = max(1, min(int(args.get("count") or 20), 200))
    return ["git", "log", f"-n{count}", "--oneline", "--decorate", "--no-color"]


def _git_branches(args: dict) -> list[str]:
    return ["git", "branch", "-vv", "--no-color"]


def _git_show(args: dict) -> list[str]:
    ref = str(args.get("ref") or "HEAD")
    # A ref is one token; anything with whitespace or a leading dash is refused
    # rather than handed to git as an option.
    if not ref or ref.startswith("-") or " " in ref or "\t" in ref:
        raise ValueError("ref must be a single revision name")
    return ["git", "show", "--stat", "--no-color", ref]


def _git_pull(args: dict) -> list[str]:
    argv = ["git", "pull", "--ff-only"]
    remote = str(args.get("remote") or "").strip()
    branch = str(args.get("branch") or "").strip()
    for part in (remote, branch):
        if part and (part.startswith("-") or " " in part):
            raise ValueError("remote and branch must be plain names")
    if remote:
        argv.append(remote)
        if branch:
            argv.append(branch)
    return argv


def _ports(args: dict) -> list[str]:
    if os.name == "nt":
        return ["netstat", "-ano", "-p", "TCP"]
    if shutil.which("ss"):
        return ["ss", "-ltnp"]
    return ["netstat", "-ltn"]


def _docker_ps(args: dict) -> list[str]:
    return ["docker", "ps", "--format", "{{json .}}"]


def _pm2_list(args: dict) -> list[str]:
    return ["pm2", "jlist"]


def _systemd_units(args: dict) -> list[str]:
    return ["systemctl", "list-units", "--type=service", "--no-pager",
            "--no-legend", "--plain"]


TOOLS: tuple[Tool, ...] = (
    Tool("git.status", "Branch and working-tree changes.", "read", "git", _git_status),
    Tool("git.diff", "Uncommitted changes, optionally staged or for one path.",
         "read", "git", _git_diff),
    Tool("git.log", "Recent commits, one line each.", "read", "git", _git_log),
    Tool("git.branches", "Local branches with their upstream and last commit.",
         "read", "git", _git_branches),
    Tool("git.show", "One revision, with its diffstat.", "read", "git", _git_show),
    Tool("git.pull", "Fast-forward pull. Mutates the working tree.",
         "mutate", "git", _git_pull, timeout=120),
    Tool("ports", "Listening TCP sockets on this machine.", "read",
         "netstat" if os.name == "nt" else "ss", _ports),
    Tool("docker.ps", "Running containers, one JSON object per line.", "read",
         "docker", _docker_ps),
    Tool("pm2.list", "PM2 processes as JSON.", "read", "pm2", _pm2_list),
    Tool("systemd.units", "Loaded systemd services.", "read", "systemctl",
         _systemd_units),
)

BY_NAME = {tool.name: tool for tool in TOOLS}

#: Commands whose output is parsed or filtered rather than shown whole.
MAX_OUTPUT = 200_000


class ToolError(ValueError):
    pass


def available(tool: Tool) -> tuple[bool, str]:
    if shutil.which(tool.binary):
        return True, ""
    return False, f"{tool.binary} is not installed on this machine"


def catalogue() -> list[dict]:
    listing = []
    for tool in TOOLS:
        ok, reason = available(tool)
        listing.append({
            "name": tool.name,
            "summary": tool.summary,
            "kind": tool.kind,
            "available": ok,
            "reason": reason,
        })
    return listing


def run(name: str, args: dict | None, cwd: Path) -> dict:
    tool = BY_NAME.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name} (see POST /tools)")
    ok, reason = available(tool)
    if not ok:
        raise ToolError(reason)

    try:
        argv = tool.build(args or {})
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except (TypeError, KeyError) as exc:
        raise ToolError(f"bad arguments for {name}: {exc}") from exc

    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=tool.timeout,
            check=False,
            # No shell, ever: the argv list is the whole command.
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return {"name": name, "ok": False, "exit_code": None,
                "output": f"{name} did not finish within {tool.timeout}s",
                "duration_ms": int((time.monotonic() - started) * 1000),
                "timed_out": True}
    except OSError as exc:
        raise ToolError(f"cannot run {tool.binary}: {exc}") from exc

    out = completed.stdout.decode("utf-8", "replace")
    err = completed.stderr.decode("utf-8", "replace")
    truncated = len(out) > MAX_OUTPUT
    if truncated:
        out = out[:MAX_OUTPUT] + f"\n… {len(out) - MAX_OUTPUT} bytes dropped …\n"
    return {
        "name": name,
        "ok": completed.returncode == 0,
        "exit_code": completed.returncode,
        "output": out if completed.returncode == 0 else (out + err),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "truncated": truncated,
        "argv": argv,          # what ran, so a surprising result is explainable
    }


def summarise_ports(raw: str) -> list[dict]:
    """Turn ``ss``/``netstat`` text into listening sockets, best effort."""
    rows: list[dict] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.lower().startswith(("netstat", "proto", "active")):
            continue
        if os.name == "nt":
            parts = line.split()
            if len(parts) >= 5 and parts[3].upper() == "LISTENING":
                rows.append({"proto": parts[0].lower(), "local": parts[1],
                             "pid": parts[4]})
        else:
            parts = line.split()
            if len(parts) < 4:
                continue
            first = parts[0].lower()
            if first in ("tcp", "tcp6", "udp", "udp6"):
                # netstat -ltn: proto, recv-q, send-q, local, peer, state
                rows.append({"proto": first, "local": parts[3],
                             "process": " ".join(parts[5:])})
            elif first == "listen":
                # ss -ltnp: state, recv-q, send-q, local, peer, process
                rows.append({"proto": "tcp", "local": parts[3],
                             "process": " ".join(parts[5:])})
    return rows[:200]


def as_json(text: str):
    """Parse a tool's output when it promised JSON, or return it unchanged."""
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


# --------------------------------------------------------------------------- #
# plugins: extra tools, declared not written
# --------------------------------------------------------------------------- #
def load_plugins(path: Path | None) -> tuple[list[Tool], list[str]]:
    """Read extra tools from a JSON file.

    A plugin is a *declaration*, not code: a name, a summary, an argv template
    and whether it mutates. Nothing is imported and nothing is evaluated, so a
    plugin cannot do anything the catalogue could not already do - which is the
    only kind of plugin worth having in a process that holds a shell.

    ``{"tools": [{"name": "compose.up", "summary": "…", "kind": "mutate",
                  "argv": ["docker", "compose", "up", "-d"],
                  "cwd": true, "timeout": 120}]}``
    """
    if not path:
        return [], []
    if not Path(path).is_file():
        return [], [f"{path} is not a file"]
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"cannot read {path}: {exc}"]

    loaded: list[Tool] = []
    problems: list[str] = []
    for entry in raw.get("tools", []) if isinstance(raw, dict) else []:
        name = str(entry.get("name") or "").strip()
        argv = entry.get("argv")
        kind = str(entry.get("kind") or "read").strip()
        if not name or not isinstance(argv, list) or not argv:
            problems.append(f"{name or '?'}: needs a name and a non-empty argv")
            continue
        if name in BY_NAME:
            problems.append(f"{name}: already a built-in tool")
            continue
        if kind not in ("read", "mutate"):
            problems.append(f"{name}: kind must be read or mutate")
            continue
        if not all(isinstance(part, str) for part in argv):
            problems.append(f"{name}: every argv element must be a string")
            continue
        binary = argv[0]
        timeout = max(1, min(int(entry.get("timeout") or 20), 3600))
        loaded.append(Tool(
            name=name,
            summary=str(entry.get("summary") or "")[:200],
            kind=kind,
            binary=binary,
            build=(lambda parts: (lambda args: list(parts)))(argv),
            timeout=timeout,
        ))
    return loaded, problems
