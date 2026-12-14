"""One-command launcher: ``python -m folderhost up``.

What it does, in order:

1. Reads ``.env`` next to the project, creating it with a fresh password the
   first time you run it.
2. Starts the folderhost server on 127.0.0.1.
3. Starts ``cloudflared`` and waits for the public https URL.
4. Tests the terminal **through that public URL** and prints the result.
5. Prints the URL + token together, ready to paste into your AI, and writes
   them to ``.folderhost/handover.txt``.
6. Keeps both processes alive until you press Ctrl+C.

Nothing here is imported by the API; it is only the friendly front door.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import envfile
from .config import VERSION, generate_token

PAGE_ASSET = Path(__file__).resolve().parent / "assets" / "index.html"

PROJECT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_DIR / ".env"
STATE_DIR = PROJECT_DIR / ".folderhost"

TUNNEL_URL = re.compile(r"https://[A-Za-z0-9][A-Za-z0-9-]*\.trycloudflare\.com")

# A brand-new trycloudflare hostname is not resolvable for the first few
# seconds. Querying it immediately can also poison the local resolver cache
# with an NXDOMAIN, so the checker waits a moment before the first attempt.
TUNNEL_SETTLE_SECONDS = 4.0
USER_AGENT = "folderhost-check/1.1 (+https://github.com/chaudharyvivek1/folderhost)"

ENV_TEMPLATE = """\
# =========================================================================
#  folderhost settings  --  this is the only file you need to edit.
#  Save it, then run:   python -m folderhost up
# =========================================================================

# 1) THE FOLDER the agent may use.
#    The API cannot name anything outside it.
#    Windows:  D:\\Vivek\\box        Linux / macOS:  /home/me/box
FOLDERHOST_ROOT={root}

# 2) THE PASSWORD.
#    Whoever has this AND the URL gets a terminal on this computer.
#    Make a new one any time with:   python -m folderhost token
FOLDERHOST_TOKEN={token}

# 3) Local port. Change only if something else already uses 8787.
FOLDERHOST_PORT={port}

# -------------------------------------------------------------------------
#  Optional. Everything below has a working default; ignore it if you like.
# -------------------------------------------------------------------------
FOLDERHOST_MAX_TIMEOUT=300
FOLDERHOST_AUDIT_LOG={audit}
# auto | none | bwrap   (bwrap = Linux only, real jail for the terminal)
FOLDERHOST_SANDBOX=auto
# 1 = refuse to start when the terminal cannot be jailed
FOLDERHOST_REQUIRE_SANDBOX=0
# Set this if you already run your own named cloudflared tunnel: the launcher
# will use this URL and not start a second tunnel.
# FOLDERHOST_PUBLIC_URL=https://box.example.com

# -------------------------------------------------------------------------
#  Permissions.
#  The routes that can destroy something, or start something that outlives
#  the request, can wait for a click in the widget at /ui.
#  Everything else runs on the token alone.
# -------------------------------------------------------------------------
# 1 = ask before running the routes listed below
FOLDERHOST_APPROVALS=1
# Any of: spawn, delete, write, move, mkdir, exec
FOLDERHOST_APPROVE_ROUTES=spawn,delete
# Seconds a request waits for a click, and what happens when nobody clicks
FOLDERHOST_APPROVAL_TIMEOUT=120
FOLDERHOST_APPROVAL_DEFAULT=deny
# Commands that skip the wait, or are refused outright. Regex, comma separated.
# FOLDERHOST_APPROVE_CMDS=^npm run dev
# FOLDERHOST_DENY_CMDS=rm -rf,curl
# Who may click Allow / Deny. Empty means anyone holding the token.
# FOLDERHOST_APPROVAL_IPS=203.0.113.7
# The widget itself. 0 = do not serve /ui.
FOLDERHOST_UI=1

# Several agents, one folder. Give each its own token AND role so the audit log
# and the widget can name who did what, and so none of them can do everything.
# Roles: viewer, developer, operator, owner. A two-part entry is a developer.
# FOLDERHOST_TOKENS=alice:paste-a-token-here:developer,bob:another:operator
# Seconds a token lives; 0 means until the server restarts.
FOLDERHOST_TOKEN_TTL=0
# MCP over Streamable HTTP, and OAuth client-credentials for clients that
# would rather fetch a token than be handed one.
FOLDERHOST_MCP=1
# Several roots, one server: a workspaces.json, or unset for the single root.
# FOLDERHOST_WORKSPACES=path/to/workspaces.json
# FOLDERHOST_OAUTH_CLIENTS=cursor-agent:s3cret-value:developer
FOLDERHOST_OAUTH_TTL=3600
# The main FOLDERHOST_TOKEN still works, as "owner".
# Undo: /delete goes to .folderhost/trash, and overwrites keep the previous
# version. Both are restorable through the API and the widget.
FOLDERHOST_TRASH=1
FOLDERHOST_HISTORY=1
FOLDERHOST_HISTORY_KEEP=10
# Advisory locks so two agents do not build the same tree at once.
FOLDERHOST_LOCKS=1
FOLDERHOST_LOCK_TTL=300

# Long-running processes (docs/SPAWN.md). Off until you set it to 1.
FOLDERHOST_ALLOW_SPAWN=0
FOLDERHOST_MAX_PROCESSES=5
FOLDERHOST_SPAWN_TTL=3600
FOLDERHOST_SPAWN_LOG_BYTES=1048576
"""


# --------------------------------------------------------------------------- #
# .env handling
# --------------------------------------------------------------------------- #
def default_root() -> Path:
    return Path.home() / "folderhost-box"


def ensure_env(path: Path = ENV_PATH, root: str | None = None,
               token: str | None = None, port: int | None = None) -> tuple[dict, bool]:
    """Return (settings, created).  Creates a friendly .env on first run."""
    created = not path.exists()
    if created:
        box = Path(root) if root else default_root()
        values = {
            "FOLDERHOST_ROOT": str(box),
            "FOLDERHOST_TOKEN": token or generate_token(),
            "FOLDERHOST_PORT": str(port or 8787),
            "FOLDERHOST_MAX_TIMEOUT": "300",
            "FOLDERHOST_AUDIT_LOG": str(box / ".folderhost" / "audit.log"),
            "FOLDERHOST_SANDBOX": "auto",
            "FOLDERHOST_REQUIRE_SANDBOX": "0",
            "FOLDERHOST_APPROVALS": "1",
            "FOLDERHOST_APPROVE_ROUTES": "spawn,delete",
            "FOLDERHOST_APPROVAL_TIMEOUT": "120",
            "FOLDERHOST_APPROVAL_DEFAULT": "deny",
            "FOLDERHOST_UI": "1",
            "FOLDERHOST_TRASH": "1",
            "FOLDERHOST_HISTORY": "1",
            "FOLDERHOST_HISTORY_KEEP": "10",
            "FOLDERHOST_TOKEN_TTL": "0",
            "FOLDERHOST_MCP": "1",
            "FOLDERHOST_OAUTH_TTL": "3600",
            "FOLDERHOST_LOCKS": "1",
            "FOLDERHOST_LOCK_TTL": "300",
            "FOLDERHOST_ALLOW_SPAWN": "0",
            "FOLDERHOST_MAX_PROCESSES": "5",
            "FOLDERHOST_SPAWN_TTL": "3600",
            "FOLDERHOST_SPAWN_LOG_BYTES": "1048576",
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            ENV_TEMPLATE.format(root=values["FOLDERHOST_ROOT"],
                                token=values["FOLDERHOST_TOKEN"],
                                port=values["FOLDERHOST_PORT"],
                                audit=values["FOLDERHOST_AUDIT_LOG"]),
            encoding="utf-8",
        )
        return values, True

    values = envfile.read(path)
    missing: list[str] = []
    if not values.get("FOLDERHOST_ROOT"):
        values["FOLDERHOST_ROOT"] = str(Path(root) if root else default_root())
        missing.append(f"FOLDERHOST_ROOT={values['FOLDERHOST_ROOT']}")
    if not values.get("FOLDERHOST_TOKEN"):
        values["FOLDERHOST_TOKEN"] = token or generate_token()
        missing.append(f"FOLDERHOST_TOKEN={values['FOLDERHOST_TOKEN']}")
    if not values.get("FOLDERHOST_PORT"):
        values["FOLDERHOST_PORT"] = str(port or 8787)
        missing.append(f"FOLDERHOST_PORT={values['FOLDERHOST_PORT']}")
    if missing:
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n# added by the launcher\n" + "\n".join(missing) + "\n")
    if root:
        values["FOLDERHOST_ROOT"] = root
    if token:
        values["FOLDERHOST_TOKEN"] = token
    if port:
        values["FOLDERHOST_PORT"] = str(port)
    return values, False


# --------------------------------------------------------------------------- #
# small HTTP helpers (stdlib only)
# --------------------------------------------------------------------------- #
def http_json(base: str, token: str, route: str, payload: dict | None = None,
              method: str = "POST", timeout: int = 30) -> dict:
    data = None
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base.rstrip("/") + route, data=data,
                                     method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def wait_health(base: str, token: str = "", timeout: float = 30.0) -> bool:
    """Wait until the server answers /healthz."""
    deadline = time.time() + timeout
    url = base.rstrip("/") + "/healthz"
    while time.time() < deadline:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=5) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def wait_public(url: str, token: str, timeout: float = 60.0,
                settle: float = TUNNEL_SETTLE_SECONDS) -> bool:
    """A fresh trycloudflare hostname needs a few seconds to resolve.

    Waiting before the first query matters: asking immediately can cache an
    NXDOMAIN locally, and then every retry fails for the cache TTL.
    """
    if settle:
        time.sleep(settle)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            http_json(url, token, "/info", method="GET", timeout=8)
            return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(1.5)
    return False


def check_terminal(url: str, token: str) -> tuple[bool, str]:
    """The whole point: prove a shell command runs, through the public URL."""
    try:
        result = http_json(url, token, "/exec",
                           {"cmd": "echo folderhost-ok", "timeout": 20})
    except Exception as exc:  # noqa: BLE001
        return False, f"request failed: {exc}"
    stdout = (result.get("stdout") or "").strip()
    ok = result.get("exit_code") == 0 and "folderhost-ok" in stdout
    return ok, f"exit {result.get('exit_code')}, stdout {stdout[:60]!r}"


def check_confined(url: str, token: str) -> tuple[bool | None, str]:
    try:
        result = http_json(url, token, "/selftest", method="GET", timeout=60)
        return bool(result.get("confined")), str(result.get("sandbox"))
    except Exception:  # noqa: BLE001
        return None, "unknown"


# --------------------------------------------------------------------------- #
# cloudflared
# --------------------------------------------------------------------------- #
def resolve_cloudflared(configured: str | None = None) -> tuple[str | None, str]:
    """Return (path_to_cloudflared, note).

    ``note`` is empty on success and says exactly what was wrong when the path
    is None: "set in .env but not there", "the folder holds X and Y", and so on.
    ``configured`` comes from FOLDERHOST_CLOUDFLARED and may be the .exe itself
    or the folder containing it (D:\\cloudflared).
    """
    value = configured or os.environ.get("FOLDERHOST_CLOUDFLARED") or ""
    if value:
        path = Path(str(value)).expanduser()
        if path.is_file():
            return str(path), ""
        if path.is_dir():
            for name in ("cloudflared.exe", "cloudflared",
                         "cloudflared-windows-amd64.exe"):
                if (path / name).is_file():
                    return str(path / name), ""
            # Only real executables: a downloaded cloudflared-windows-amd64.tgz
            # or .zip must never be picked up and "run".
            matches = [p for p in sorted(path.glob("cloudflared*"))
                       if p.is_file() and p.suffix.lower() in ("", ".exe")]
            if matches:
                return str(matches[0]), ""
            try:
                listing = [p.name for p in sorted(path.iterdir())[:6]]
            except OSError:
                listing = []
            inside = ", ".join(listing) if listing else "nothing"
            return None, (f"FOLDERHOST_CLOUDFLARED={value} is a folder, but it "
                          f"holds no cloudflared* file (it holds: {inside})")
        # Walk up to the nearest folder that does exist, so the message can
        # show what is actually there instead of just "no such file".
        ancestor = path.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        try:
            near = [p.name for p in sorted(ancestor.iterdir())[:6]]
        except OSError:
            near = []
        hint = f" - {ancestor} holds: {', '.join(near)}" if near else ""
        return None, f"FOLDERHOST_CLOUDFLARED={value} does not exist{hint}"

    found = shutil.which("cloudflared")
    if found:
        return found, ""
    candidates = [
        Path.home() / "AppData/Local/Microsoft/WinGet/Links/cloudflared.exe",
        Path("C:/Program Files/cloudflared/cloudflared.exe"),
        Path("/usr/local/bin/cloudflared"),
        Path("/opt/homebrew/bin/cloudflared"),
        Path("/usr/bin/cloudflared"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate), ""
    # (falls through to the shared failure note below)
    return None, "cloudflared is not on PATH and was not found in the usual places"


def find_cloudflared(configured: str | None = None) -> str | None:
    """Backwards-compatible wrapper around :func:`resolve_cloudflared`."""
    return resolve_cloudflared(configured)[0]


# cloudflared is chatty: a healthy start prints ~40 INF lines (connectivity
# pre-checks, ICMP proxy notes, version banners) around the one line that
# matters. Keep the useful ones, hide the rest unless --verbose.
_TUNNEL_KEEP = re.compile(
    r"(trycloudflare\.com"
    r"|Registered tunnel connection"
    r"|quick Tunnel has been created"
    r"|\bERR\b|\bWRN\b|\bWARN\b|error|failed|refused|denied|invalid|unauthor)",
    re.IGNORECASE,
)


def tunnel_line_matters(text: str) -> bool:
    return bool(_TUNNEL_KEEP.search(text))


def _pump(stream, prefix: str, on_line=None, keep=None) -> None:
    """Echo a child's output. ``keep`` filters what is printed (not what is
    scanned), so the URL is still scraped from lines we choose not to show."""
    try:
        for line in stream:
            text = line.rstrip()
            if not text:
                continue
            if keep is None or keep(text):
                print(f"{prefix}{text}", flush=True)
            if on_line:
                on_line(text)
    except (ValueError, OSError):
        pass


def start_tunnel(cloudflared: str, port: int, timeout: float = 90.0,
                 verbose: bool = False):
    """Start a quick tunnel and wait for its https URL."""
    proc = subprocess.Popen(
        [cloudflared, "tunnel", "--url", f"http://127.0.0.1:{port}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    found: dict[str, str] = {}
    ready = threading.Event()

    def on_line(text: str) -> None:
        match = TUNNEL_URL.search(text)
        if match and not ready.is_set():
            found["url"] = match.group(0)
            ready.set()

    threading.Thread(target=_pump,
                     args=(proc.stdout, "  [tunnel] ", on_line,
                           None if verbose else tunnel_line_matters),
                     daemon=True).start()
    ready.wait(timeout)
    return proc, found.get("url")


# --------------------------------------------------------------------------- #
# output
# --------------------------------------------------------------------------- #
def _line(char: str = "=") -> str:
    return char * 74


def render_handover(url: str, token: str, root: str, sandbox: str,
                    confined: bool | None, exec_ok: bool, exec_detail: str,
                    show_token: bool = False) -> str:
    jail_note = {
        True: "terminal is confined to the folder",
        False: "terminal is NOT confined; the API still is",
        None: "confinement unknown",
    }[confined]
    status = "PASSED" if exec_ok else "FAILED"
    # Printing the secret is what gets it pasted into chats and screenshots.
    # Default to hiding it; the file it already lives in is named instead.
    secret = token if show_token else f"<hidden, {len(token)} chars>"
    token_line = (token if show_token
                  else f"<hidden, {len(token)} chars> - in "
                       f".folderhost{os.sep}ai-prompt.md")
    local_only = url.startswith(("http://127.0.0.1", "http://localhost"))
    body = [
        _line(),
        f"  FOLDERHOST {VERSION} - LIVE",
        _line(),
        f"  URL       {url}",
        f"  TOKEN     {token_line}",
        f"  FOLDER    {root}",
        f"  SANDBOX   {sandbox}  ({jail_note})",
        "",
        f"  TERMINAL TEST: {status}   {exec_detail}",
    ]
    if local_only:
        body.append("  NOTE: this URL only works on this computer. Install cloudflared")
        body.append("        (winget install --id Cloudflare.cloudflared) and run again to")
        body.append("        get a public https URL your AI can reach.")
    body += [
        "",
        "  --- paste these two lines into your AI ---------------------------",
        f"  URL:   {url}",
        f"  Token: {secret}",
        "  (keep them out of chats and screenshots: this pair is the key)",
        "  (.folderhost/ai-prompt.md already contains both, ready to paste)",
        "",
        "  --- run a command yourself (PowerShell) --------------------------",
        f'  curl.exe -sS "{url}/exec" -H "Authorization: Bearer {secret}" '
        '-H "Content-Type: application/json" -d "{\\"cmd\\":\\"dir\\"}"',
        "",
        "  --- the same, bash / macOS ---------------------------------------",
        f"  curl -sS '{url}/exec' -H 'Authorization: Bearer {secret}' \\",
        "       -H 'Content-Type: application/json' -d '{\"cmd\":\"ls -la\"}'",
        "",
        "  --- files written for you ----------------------------------------",
        f"  {STATE_DIR / 'handover.txt'}",
        f"  {STATE_DIR / 'ai-prompt.md'}",
        _line(),
        "  Press Ctrl+C to stop the server and the tunnel.",
        _line(),
    ]
    return "\n".join(body)


SYSTEM_PROMPT = """\
You have a terminal on my computer through the folderhost API.

URL:   {url}
Token: {token}

Send every request with the header:  Authorization: Bearer {token}

Endpoints (JSON in, JSON out):
  POST /exec    {{"cmd": "dir", "cwd": ".", "timeout": 120}}
  POST /read    {{"path": "src/app.py"}}
  POST /write   {{"path": "src/app.py", "content": "..."}}
  POST /list    {{"path": ".", "depth": 2}}
  POST /search  {{"pattern": "TODO", "glob": "*.py"}}
  GET  /info    machine, disk and limits
  GET  /selftest

Rules:
- Every path is relative to the folder root. Never use absolute paths or "..";
  the server refuses them with 403.
- The shell is {shell}. Match its syntax.
- Read before you write: /list, then /read, then change things.
- Run the tests after every change and show me the failing output.
- Long jobs: pass a timeout; the server caps it at 300 seconds.
"""


def write_handover(url: str, token: str, root: str, text: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "handover.txt").write_text(text + "\n", encoding="utf-8")
    shell = "cmd.exe" if os.name == "nt" else "bash"
    (STATE_DIR / "ai-prompt.md").write_text(
        SYSTEM_PROMPT.format(url=url, token=token, shell=shell), encoding="utf-8"
    )


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def _stop(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run(args: argparse.Namespace) -> int:
    values, created = ensure_env(ENV_PATH, root=args.root, token=args.token,
                                 port=args.port)
    root = Path(values["FOLDERHOST_ROOT"]).expanduser()
    token = values["FOLDERHOST_TOKEN"]
    port = int(values.get("FOLDERHOST_PORT") or 8787)

    if created:
        print(f"  created {ENV_PATH}")
        print("  (edit it any time to change the folder or the password)\n")
    root.mkdir(parents=True, exist_ok=True)

    child_env = {**os.environ, **values}

    # ---- 1. server -------------------------------------------------------
    print("  [1/3] starting folderhost ...")
    server = subprocess.Popen(
        [sys.executable, "-m", "folderhost", "serve", "--log-level", args.log_level],
        cwd=str(PROJECT_DIR), env=child_env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    threading.Thread(target=_pump, args=(server.stdout, "  [server] "),
                     daemon=True).start()

    local = f"http://127.0.0.1:{port}"
    if not wait_health(local, token, timeout=30):
        print("\n  The server did not start. Last lines above usually say why.",
              file=sys.stderr)
        _stop(server)
        return 1
    print(f"  [1/3] server up on {local}")

    # ---- 2. tunnel -------------------------------------------------------
    tunnel = None
    url = values.get("FOLDERHOST_PUBLIC_URL", "").strip().rstrip("/")
    if args.no_tunnel:
        url = local
        print("  [2/3] tunnel skipped (--no-tunnel): local URL only")
    elif url:
        print(f"  [2/3] using FOLDERHOST_PUBLIC_URL from .env: {url}")
    else:
        cloudflared, note = resolve_cloudflared(
            args.cloudflared or values.get("FOLDERHOST_CLOUDFLARED"))
        if not cloudflared:
            print("  [2/3] no cloudflared - local URL only")
            print("")
            if note:
                print(f"        {note}")
                print("")
            print("        Fix it either way:")
            print("          1. install:  winget install --id Cloudflare.cloudflared")
            print("          2. or point at the file you already have, in .env:")
            print("             FOLDERHOST_CLOUDFLARED=D:\\cloudflared\\cloudflared.exe")
            print("        Check the exact name first:  dir D:\\cloudflared")
            print("")
            url = local
        else:
            print("  [2/3] starting cloudflared tunnel ...")
            tunnel, url = start_tunnel(cloudflared, port, verbose=args.verbose)
            if not url:
                print("\n  cloudflared did not print a URL. Its output is above.",
                      file=sys.stderr)
                _stop(server)
                _stop(tunnel)
                return 1
            print(f"  [2/3] tunnel up: {url}")
            print("        (first request can take a few seconds)")

    # ---- 3. prove the terminal works -------------------------------------
    where = "through the public URL" if url != local else "locally"
    print(f"  [3/3] testing the terminal {where} ...")
    if url != local:
        wait_public(url, token, timeout=60)
    exec_ok, exec_detail = check_terminal(url, token)
    confined, sandbox = check_confined(url, token)

    text = render_handover(url, token, str(root), sandbox, confined, exec_ok,
                           exec_detail, show_token=args.show_token)
    print()
    print(text)
    write_handover(url, token, str(root), text)

    if not exec_ok:
        print("\n  The terminal test failed. Nothing to hand over yet - check the")
        print("  [server] and [tunnel] lines above, then run again.\n")

    # ---- stay alive ------------------------------------------------------
    try:
        while True:
            if server.poll() is not None:
                print("\n  The server exited. Stopping.")
                break
            if tunnel is not None and tunnel.poll() is not None:
                print("\n  The tunnel exited (the URL is now dead). Stopping.")
                break
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n  Stopping ...")
    finally:
        _stop(tunnel)
        _stop(server)
    return 0 if exec_ok else 1


# Names that must never be published by a password-less static server.
_RISKY_NAMES = {".env", ".folderhost", ".git", ".ssh", "id_rsa", "id_ed25519",
                "credentials", ".aws", ".npmrc", ".netrc"}


def risky_entries(root: Path) -> list[str]:
    """Things in ``root`` that would be a disaster to publish without a password."""
    try:
        names = [entry.name for entry in root.iterdir()]
    except OSError:
        return []
    found = []
    for name in names:
        lowered = name.lower()
        if lowered in _RISKY_NAMES or lowered.endswith((".pem", ".pfx", ".key")):
            found.append(name)
    return sorted(found)


def has_index(root: Path) -> bool:
    """True when the folder has a page to serve at /."""
    return any((root / name).is_file() for name in ("index.html", "index.htm"))


def _wait_port(port: int, timeout: float = 20.0) -> bool:
    import socket

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.25)
    return False


def _http_status(url: str, timeout: float = 45.0,
                 settle: float = TUNNEL_SETTLE_SECONDS) -> tuple[int | None, int, str]:
    """(status, bytes, reason) for a plain GET.

    ``settle`` exists because a fresh trycloudflare hostname needs a few
    seconds before DNS answers; asking too early can cache an NXDOMAIN locally
    and make every later attempt fail too.
    """
    if settle:
        time.sleep(settle)
    deadline = time.time() + timeout
    reason = "no response"
    while time.time() < deadline:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.status, len(response.read(4096)), ""
        except urllib.error.HTTPError as exc:
            return exc.code, 0, ""
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", exc)) or exc.__class__.__name__
        except OSError as exc:
            reason = str(exc) or exc.__class__.__name__
        time.sleep(2.0)
    return None, 0, reason


def share(folder: str, port: int = 8000, cloudflared_path: str | None = None,
          force: bool = False) -> int:
    """Serve one folder over a tunnel - no password, so keep it boring.

    This is for a page or a report you want to look at from a phone, not for
    anything private.
    """
    root = Path(folder).expanduser()
    if not root.exists() or not root.is_dir():
        print(f"  Not a folder: {root}", file=sys.stderr)
        return 1

    risky = risky_entries(root)
    if risky and not force:
        print("  Refusing to publish this folder without a password.\n")
        print(f"  {root} contains: {', '.join(risky)}")
        print("  Anyone with the link could download those. Serve a subfolder")
        print("  instead (e.g. .\\site), or pass --force if you accept the risk.\n")
        return 1

    print(f"  serving {root} on http://127.0.0.1:{port}")
    if not has_index(root):
        print("  note: no index.html in that folder - the URL will show a file")
        print("        listing instead of a page (256 bytes and a bare list).")
    server = subprocess.Popen(
        # --bind is explicit because the default (all interfaces) is both
        # broader than a share needs and slower to come up on macOS.
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(root)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    tunnel = None
    try:
        if not _wait_port(port, 30):
            print("  The static server did not start (is the port busy?).", file=sys.stderr)
            return 1
        print("  static server up")

        cloudflared, note = resolve_cloudflared(cloudflared_path)
        if not cloudflared:
            print("  no cloudflared - local only")
            if note:
                print(f"  {note}")
            print(f"\n  URL: http://127.0.0.1:{port}")
            print("  Press Ctrl+C to stop.")
            while True:
                time.sleep(1)
        print("  opening tunnel ...")
        tunnel, url = start_tunnel(cloudflared, port)
        if not url:
            print("  cloudflared did not give a URL.", file=sys.stderr)
            return 1
        print("  checking ...")
        local_status, local_size, _ = _http_status(
            f"http://127.0.0.1:{port}/", timeout=10, settle=0)
        status, size, reason = _http_status(url)

        print()
        print(_line())
        print("  PAGE IS LIVE")
        print(_line())
        print(f"  URL        {url}")
        print(f"  folder     {root}")
        if local_status:
            print(f"  origin     HTTP {local_status}, {local_size} bytes "
                  f"(127.0.0.1:{port})")
        else:
            print(f"  origin     no answer on 127.0.0.1:{port}")
        if status:
            print(f"  check      HTTP {status}, {size} bytes on the first GET")
            if not has_index(root):
                print("             ^ that is the folder listing, not a page:")
                print("               add an index.html to serve something")
        else:
            print(f"  check      could not reach it from here ({reason})")
            if local_status:
                print("             the page itself is fine - only the NAME is not")
                print("             resolving yet. Your resolver cached a miss.")
                print("             Try:  ipconfig /flushdns")
                print("                   nslookup " + url.split("//")[-1].split("/")[0]
                      + " 1.1.1.1")
                print("             A browser using secure DNS (DoH) will usually")
                print("             open it even while this check fails.")
            else:
                print("             nothing is answering on the local port either -")
                print("             the static server is not running")
        print("")
        print("  NO PASSWORD. Anyone with that link can read every file in")
        print("  that folder until you press Ctrl+C.")
        print(_line())
        print("  Press Ctrl+C to stop.")
        print(_line())
        while True:
            if server.poll() is not None:
                print("  static server exited.")
                break
            if tunnel is not None and tunnel.poll() is not None:
                print("  tunnel exited.")
                break
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n  Stopping ...")
    finally:
        _stop(tunnel)
        _stop(server)
    return 0


BUGGY_CALC = """\
def add(a, b):
    return a - b          # deliberate bug: subtraction instead of addition


if __name__ == "__main__":
    result = add(2, 3)
    assert result == 5, f"add(2, 3) returned {result}, expected 5"
    print("ok")
"""

FIXED_CALC = """\
def add(a, b):
    return a + b


if __name__ == "__main__":
    result = add(2, 3)
    assert result == 5, f"add(2, 3) returned {result}, expected 5"
    print("ok")
"""


def demo(base_url: str | None = None, token: str | None = None) -> int:
    """Prove the API can write a file, run it, see it fail, fix it, and re-run.

    This is the question the whole project exists to answer: can an agent do
    real work in this folder? Everything below goes through the HTTP API, not
    the local filesystem, so a PASS means the API is genuinely usable.
    """
    values, _ = ensure_env(ENV_PATH)
    token = token or values.get("FOLDERHOST_TOKEN") or ""
    port = int(values.get("FOLDERHOST_PORT") or 8787)
    base = (base_url or f"http://127.0.0.1:{port}").rstrip("/")
    folder = "folderhost-demo"
    script = f"{folder}/calc.py"

    print()
    print(_line())
    print("  FOLDERHOST DEMO - can an agent work in this folder?")
    print(_line())
    print(f"  API    {base}")
    print(f"  files  {folder}/")
    print("")

    results: list[tuple[str, bool, str]] = []

    def step(name: str, ok: bool, detail: str) -> bool:
        results.append((name, ok, detail))
        print(f"  {'PASS' if ok else 'FAIL'}  {name:<34} {detail}")
        return ok

    python = f'"{sys.executable}"'

    try:
        info = http_json(base, token, "/info", method="GET", timeout=20)
        step("server answers", True, f"sandbox={info.get('sandbox')}")
    except Exception as exc:  # noqa: BLE001
        step("server answers", False, str(exc))
        print("\n  Start it first:  python -m folderhost up\n")
        return 1

    try:
        written = http_json(base, token, "/write",
                            {"path": script, "content": BUGGY_CALC}, timeout=20)
        step("write a file with a bug", True, f"{script} ({written['bytes_written']} bytes)")
    except Exception as exc:  # noqa: BLE001
        step("write a file with a bug", False, str(exc))
        return 1

    run1 = http_json(base, token, "/exec",
                     {"cmd": f"{python} {script}", "timeout": 60}, timeout=90)
    output = (run1.get("stderr") or "") + (run1.get("stdout") or "")
    failed_as_expected = run1.get("exit_code") not in (0, None) and "assert" in output.lower()
    step("run it and see it fail", failed_as_expected,
         f"exit {run1.get('exit_code')}, "
         + ("AssertionError" if "assert" in output.lower() else "no assertion in output"))

    http_json(base, token, "/write",
              {"path": script, "content": FIXED_CALC}, timeout=20)
    step("fix the bug by writing again", True, script)

    run2 = http_json(base, token, "/exec",
                     {"cmd": f"{python} {script}", "timeout": 60}, timeout=90)
    step("run it again", run2.get("exit_code") == 0,
         f"exit {run2.get('exit_code')}, stdout {(run2.get('stdout') or '').strip()[:20]!r}")

    read = http_json(base, token, "/read", {"path": script}, timeout=20)
    step("read it back", "a + b" in read.get("content", ""),
         f"{read.get('size')} bytes")

    listing = http_json(base, token, "/list", {"path": folder}, timeout=20)
    names = [entry["name"] for entry in listing.get("entries", [])]
    step("list the folder", "calc.py" in names, ", ".join(names) or "empty")

    passed = sum(1 for _, ok, _ in results if ok)
    print()
    print(_line())
    if passed == len(results):
        print("  ALL PASSED - an agent can write files, run code and debug here.")
        print(f"  Files it created:  {folder}/calc.py")
    else:
        print(f"  {passed}/{len(results)} passed - the FAIL lines above say why.")
    print(_line())
    return 0 if passed == len(results) else 1


def write_page(folder: str, force: bool = False) -> int:
    """Drop a ready-made index.html into a folder - no pasting, no downloading."""
    root = Path(folder).expanduser()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"  Cannot create {root}: {exc}", file=sys.stderr)
        return 1
    target = root / "index.html"
    if target.exists() and not force:
        print(f"  {target} already exists - pass --force to replace it")
        print(f"  ({target.stat().st_size} bytes)")
        return 1
    try:
        template = PAGE_ASSET.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"  The built-in page is missing from this install: {exc}", file=sys.stderr)
        return 1
    import html as _html

    page = template.replace("{{FOLDER}}", _html.escape(str(root)))
    target.write_text(page, encoding="utf-8")
    print(f"  wrote {target}  ({len(page.encode('utf-8'))} bytes)")
    print("")
    print("  now serve it:   python -m folderhost share \"" + str(root) + "\"")
    return 0


def rotate_token(env_path: Path = ENV_PATH, show: bool = False) -> int:
    """Replace the password in .env without printing it.

    The point is that nobody has to copy a secret through a terminal, a
    screenshot or a chat window to change it.
    """
    values, created = ensure_env(env_path)
    new = generate_token()
    text = env_path.read_text(encoding="utf-8")
    pattern = re.compile(r"(?m)^(\s*(?:export\s+)?FOLDERHOST_TOKEN\s*=).*$")
    if pattern.search(text):
        text = pattern.sub(lambda match: match.group(1) + new, text, count=1)
    else:
        text = text.rstrip("\n") + f"\nFOLDERHOST_TOKEN={new}\n"
    env_path.write_text(text, encoding="utf-8")

    if envfile.read(env_path).get("FOLDERHOST_TOKEN") != new:
        print("  Could not update .env - check that the file is writable.", file=sys.stderr)
        return 1

    print(f"  new password written to {env_path}")
    print(f"  {len(new)} characters, not shown. The old one stops working on restart.")
    print("")
    print("  restart the server:   Ctrl+C in the running window, then")
    print("                        python -m folderhost up")
    if show:
        print("")
        print(f"  FOLDERHOST_TOKEN={new}")
    else:
        print("")
        print("  Need to see it?  python -m folderhost rotate --show")
        print("  (better: hand over .folderhost/ai-prompt.md, which is rewritten")
        print("   on every `up`, instead of pasting the token anywhere.)")
    return 0


def check(url: str, token: str) -> int:
    url = url.rstrip("/")
    print(f"  checking {url}")
    ok, detail = check_terminal(url, token)
    confined, sandbox = check_confined(url, token)
    print(f"  terminal test: {'PASSED' if ok else 'FAILED'}  {detail}")
    print(f"  sandbox: {sandbox}  confined: {confined}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    # Line-buffer our own output: when stdout is a pipe or a redirected file it
    # is block-buffered by default, and the handover box would stay invisible
    # until the process exits.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, OSError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        prog="folderhost up",
        description="Start the server, open a Cloudflare tunnel, print the URL "
                    "and password, and test the terminal.",
    )
    parser.add_argument("--no-tunnel", action="store_true",
                        help="local URL only, no cloudflared")
    parser.add_argument("--root", help="override the folder (also written to .env)")
    parser.add_argument("--token", help="override the password")
    parser.add_argument("--port", type=int, help="override the local port")
    parser.add_argument("--log-level", default="warning",
                        help="server log level (default: warning, quiet)")
    parser.add_argument("--cloudflared", metavar="PATH",
                        help="path to cloudflared(.exe), or the folder holding it")
    parser.add_argument("--check", metavar="URL",
                        help="only test an existing URL with the token from .env")
    parser.add_argument("--demo", action="store_true",
                        help="prove the API can write, run and debug a file, then exit")
    parser.add_argument("--page", metavar="FOLDER",
                        help="write a ready-made index.html into a folder and exit")
    parser.add_argument("--share", metavar="FOLDER",
                        help="serve a folder over a tunnel (no password) and exit")
    parser.add_argument("--force", action="store_true",
                        help="with --share: publish even if the folder holds secrets")
    parser.add_argument("--rotate", action="store_true",
                        help="write a new password into .env (not printed) and exit")
    parser.add_argument("--show", action="store_true",
                        help="with --rotate: also print the new password")
    parser.add_argument("--show-token", action="store_true",
                        help="print the password in the handover box (it is hidden by default)")
    parser.add_argument("--verbose", action="store_true",
                        help="show all cloudflared output, not just the useful lines")
    args = parser.parse_args(argv)

    if args.demo:
        return demo(args.check, args.token)

    if args.page:
        return write_page(args.page, force=args.force)

    if args.share:
        return share(args.share, port=args.port or 8000,
                     cloudflared_path=args.cloudflared, force=args.force)

    if args.rotate:
        return rotate_token(ENV_PATH, show=args.show)

    if args.check:
        values, _ = ensure_env(ENV_PATH)
        return check(args.check, args.token or values["FOLDERHOST_TOKEN"])
    return run(args)
