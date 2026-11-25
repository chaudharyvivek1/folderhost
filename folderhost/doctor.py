"""``python -m folderhost doctor`` - a health report you can safely paste.

It checks the .env, the folder, the running server, the tunnel binary and the
audit log, then prints one block. The password is **never** printed: only its
length. That is the whole point - the report is meant to be pasted into a chat
or an issue.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import envfile
from .config import VERSION
from .launcher import ENV_PATH, PROJECT_DIR, check_confined, check_terminal, find_cloudflared

MAX_LIST = 12
MAX_LOG_LINES = 3


def _human(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _get(url: str, token: str | None = None, timeout: float = 5.0) -> dict | None:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _scan_folder(root: Path) -> tuple[int, int, list[str]]:
    """(file count, total bytes, first few names) - bounded, never recursive-forever."""
    count = 0
    total = 0
    names: list[str] = []
    try:
        for entry in os.scandir(root):
            if len(names) < MAX_LIST:
                suffix = "/" if entry.is_dir(follow_symlinks=False) else ""
                names.append(entry.name + suffix)
            if entry.is_file(follow_symlinks=False):
                count += 1
                try:
                    total += entry.stat().st_size
                except OSError:
                    pass
    except OSError as exc:
        names.append(f"<cannot list: {exc}>")
    return count, total, sorted(names)


def _tail_log(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-MAX_LOG_LINES:]:
        out.append(line[:200] + ("…" if len(line) > 200 else ""))
    return out


def build_report() -> tuple[str, bool]:
    """Return (report text, all_ok)."""
    lines: list[str] = []
    problems: list[str] = []

    def row(label: str, value: str) -> None:
        lines.append(f"  {label:<18} {value}")

    lines.append("=" * 68)
    lines.append(f"  folderhost doctor   v{VERSION}")
    lines.append("=" * 68)
    lines.append("")
    lines.append("  MACHINE")
    row("platform", f"{platform.system()} {platform.release()} ({platform.machine()})")
    row("python", f"{sys.version.split()[0]}  ({sys.executable})")
    row("cpu_count", str(os.cpu_count()))
    row("cwd", str(Path.cwd()))
    row("project", str(PROJECT_DIR))

    # ---- .env -----------------------------------------------------------
    lines.append("")
    lines.append("  SETTINGS  (.env)")
    values = envfile.read(ENV_PATH)
    if not values:
        row(".env", f"MISSING  ({ENV_PATH})")
        problems.append("No .env yet - run:  python -m folderhost up")
        token = ""
        root = None
        port = 8787
    else:
        row(".env", str(ENV_PATH))
        token = values.get("FOLDERHOST_TOKEN", "")
        root = Path(values["FOLDERHOST_ROOT"]).expanduser() if values.get("FOLDERHOST_ROOT") else None
        port = int(values.get("FOLDERHOST_PORT") or 8787)
        row("token", f"set, {len(token)} characters (not shown)")
        if len(token) < 24:
            problems.append("The password is shorter than 24 characters. Make a new one: python -m folderhost token")
        row("port", str(port))
        row("sandbox setting", values.get("FOLDERHOST_SANDBOX", "auto (default)"))
        public = values.get("FOLDERHOST_PUBLIC_URL", "")
        if public:
            row("public URL (fixed)", public)

    # ---- the folder -----------------------------------------------------
    lines.append("")
    lines.append("  THE FOLDER")
    if root is None:
        row("root", "NOT SET")
        problems.append("FOLDERHOST_ROOT is not set in .env")
    else:
        row("root", str(root))
        if not root.exists():
            row("exists", "NO")
            problems.append(f"The folder does not exist: {root}")
        elif not root.is_dir():
            row("exists", "NO (not a directory)")
            problems.append(f"FOLDERHOST_ROOT is not a directory: {root}")
        else:
            row("exists", "yes")
            count, total, names = _scan_folder(root)
            row("entries", f"{len(names)}+ shown, {count} files, {_human(total)} in the top level")
            usage = shutil.disk_usage(root)
            row("disk free", _human(usage.free))
            for name in names:
                lines.append(f"      - {name}")
            probe = root / ".folderhost-doctor.tmp"
            try:
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
                row("writable", "yes")
            except OSError as exc:
                row("writable", f"NO ({exc})")
                problems.append(f"The folder is not writable by this user: {root}")

    # ---- the server -----------------------------------------------------
    lines.append("")
    lines.append("  THE SERVER")
    base = f"http://127.0.0.1:{port}"
    if _port_open("127.0.0.1", port):
        row("port", f"{port} is open")
        health = _get(f"{base}/healthz")
        if health:
            row("healthz", f"ok (v{health.get('version')})")
            info = _get(f"{base}/info", token) if token else None
            if info:
                row("/info", f"sandbox={info.get('sandbox')} isolated={info.get('isolated')}")
                row("serving", str(info.get("root")))
                if root is not None and str(info.get("root")) != str(root):
                    problems.append(
                        "The running server is serving a different folder than .env says - restart it"
                    )
            else:
                row("/info", "401 or unreachable - the password may not match this server")
                problems.append("The running server rejects the token in .env (old process? restart it)")
            if token:
                ok, detail = check_terminal(base, token)
                row("terminal test", f"{'PASSED' if ok else 'FAILED'}  {detail}")
                if not ok:
                    problems.append("A shell command through the API failed - see the terminal test above")
                confined, sandbox = check_confined(base, token)
                row("confinement", f"{sandbox}  confined={confined}")
        else:
            row("healthz", "no answer")
            problems.append(f"Something is on port {port} but it is not answering /healthz")
    else:
        row("port", f"{port} is CLOSED")
        problems.append(f"Nothing is listening on 127.0.0.1:{port} - start it: python -m folderhost up")

    # ---- tunnel ---------------------------------------------------------
    lines.append("")
    lines.append("  CLOUDFLARE TUNNEL")
    configured = values.get("FOLDERHOST_CLOUDFLARED", "")
    cloudflared = find_cloudflared(configured)
    if configured:
        row("configured", configured)
    if cloudflared:
        row("cloudflared", cloudflared)
        try:
            version = subprocess.run([cloudflared, "--version"], capture_output=True,
                                     text=True, timeout=10)
            row("version", (version.stdout or version.stderr).strip()[:80] or "unknown")
        except (OSError, subprocess.SubprocessError):
            row("version", "could not run")
    else:
        row("cloudflared", "NOT FOUND")
        if configured:
            problems.append(
                f"FOLDERHOST_CLOUDFLARED points at {configured} but no cloudflared was found there"
            )
        else:
            problems.append(
                "Install cloudflared (winget install --id Cloudflare.cloudflared), or "
                "point FOLDERHOST_CLOUDFLARED in .env at the .exe you already have"
            )

    # ---- audit ----------------------------------------------------------
    lines.append("")
    lines.append("  AUDIT LOG")
    log_path = Path(values.get("FOLDERHOST_AUDIT_LOG", "")).expanduser() if values.get("FOLDERHOST_AUDIT_LOG") else None
    if log_path and log_path.exists():
        row("file", f"{log_path}  ({_human(log_path.stat().st_size)})")
        for line in _tail_log(log_path):
            lines.append(f"      {line}")
    else:
        row("file", "not written yet")

    # ---- verdict --------------------------------------------------------
    lines.append("")
    lines.append("=" * 68)
    if problems:
        lines.append(f"  {len(problems)} THING(S) TO FIX")
        for problem in problems:
            lines.append(f"   - {problem}")
    else:
        lines.append("  ALL CHECKS PASSED")
    lines.append("=" * 68)
    lines.append("  This report contains no password. Safe to paste or attach.")
    lines.append("=" * 68)
    return "\n".join(lines), not problems


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, OSError, ValueError):
            pass
    report, ok = build_report()
    print(report)
    return 0 if ok else 1
