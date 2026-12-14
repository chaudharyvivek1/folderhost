"""Runtime configuration, read from environment variables or CLI flags."""

from __future__ import annotations

import os
import secrets
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "1.19.0"


class ConfigError(RuntimeError):
    pass


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


#: Where a headless browser usually lives.  Checked only when the operator has
#: not said, and only so /info can answer "here it is" instead of "install one".
BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
)


def resolve_browser(configured: str | None) -> str:
    """The browser an agent should drive, as an absolute path, or "".

    FOLDERHOST_BROWSER wins when it is set - and is kept even if the file is not
    there, because a typo should be visible in /info rather than silently
    replaced by a different browser.  Otherwise the usual suspects are checked,
    which is what makes ``--screenshot`` work without configuration on a machine
    that already has Edge or Chrome.
    """
    text = (configured or "").strip().strip('"').strip("'")
    if text:
        return str(Path(text).expanduser())
    for candidate in BROWSER_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome",
                 "msedge", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _workspaces_path(raw: str | None) -> Path | None:
    """The workspace file, or None for the single-root shape.

    Set explicitly it must exist; left unset, a ``workspaces.json`` beside the
    project is picked up if there is one.  Silence is not an option: a file
    somebody wrote and the server ignored would be worse than no feature.
    """
    text = (raw or "").strip()
    if text:
        path = Path(text).expanduser()
        if not path.is_file():
            raise ConfigError(f"FOLDERHOST_WORKSPACES points at {path}, which is not a file")
        return path.resolve()
    for candidate in (Path("workspaces.json"), Path(__file__).resolve().parent.parent / "workspaces.json"):
        if candidate.is_file():
            return candidate.resolve()
    return None


def _optional_path(raw: str | None) -> Path | None:
    """A path that is allowed not to exist yet, unlike FOLDERHOST_WORKSPACES."""
    text = (raw or "").strip()
    return Path(text).expanduser().resolve() if text else None


def _csv(name: str) -> tuple[str, ...]:
    """Comma or whitespace separated list, e.g. an IP allowlist."""
    raw = os.environ.get(name) or ""
    parts = [p.strip() for chunk in raw.split(",") for p in chunk.split()]
    return tuple(p for p in parts if p)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def bwrap_available() -> bool:
    return sys.platform.startswith("linux") and shutil.which("bwrap") is not None


@dataclass(frozen=True)
class Config:
    root: Path
    token: str
    host: str = "127.0.0.1"
    port: int = 8787
    default_timeout: int = 60
    max_timeout: int = 300
    max_output: int = 262_144          # bytes kept per stream before truncating
    max_read: int = 2_097_152          # bytes a single /read may return
    max_concurrency: int = 2           # simultaneous /exec calls
    max_file_write: int = 8_388_608    # bytes a single /write accepts
    sandbox: str = "auto"              # requested: auto | none | bwrap
    sandbox_resolved: str = "none"     # what will actually be used
    sandbox_net: bool = True           # give sandboxed commands network access
    require_sandbox: bool = False      # refuse to start unsandboxed
    allow_delete: bool = True
    trust_proxy: bool = False          # trust CF-Connecting-IP from any peer
    docs: bool = False                 # serve /docs and /openapi.json
    allow_ips: tuple[str, ...] = ()    # CIDR/IP allowlist; empty means anyone
    security_headers: bool = True      # send HSTS / nosniff / frame-deny
    allow_spawn: bool = False          # /spawn family; off unless you ask
    max_processes: int = 5             # simultaneously running spawned processes
    spawn_ttl: int = 3_600             # seconds before a spawn is reaped
    spawn_log_bytes: int = 1_048_576   # cap on a spawn log, and on one /logs read
    approvals: bool = True             # gate the risky routes behind a click
    approve_routes: tuple[str, ...] = ("spawn", "delete", "tool", "oauth")
    approval_timeout: int = 120        # seconds a request waits for a click
    approval_default: str = "deny"     # what happens when nobody clicks
    approve_cmds: tuple[str, ...] = ()  # regexes that skip the wait
    deny_cmds: tuple[str, ...] = ()     # regexes refused outright
    approval_ips: tuple[str, ...] = ()  # who may click; empty = any token holder
    ui: bool = True                    # serve the widget at /ui
    named_tokens: tuple[str, ...] = ()  # "name:token[:role]" pairs, FOLDERHOST_TOKENS
    token_ttl: int = 0                 # seconds a token lives; 0 = until restart
    workspaces_file: Path | None = None  # FOLDERHOST_WORKSPACES: a JSON file
    mcp: bool = True                   # serve MCP over HTTP at POST /mcp
    oauth_clients: tuple[str, ...] = ()  # "id:secret[:role]" for /oauth/token
    oauth_ttl: int = 3_600             # seconds an issued OAuth token lives
    public_url: str = ""               # issuer advertised in OAuth metadata
    trash: bool = True                 # /delete moves instead of unlinking
    history: bool = True               # keep the previous contents of a file
    history_keep: int = 10             # versions kept per path
    locks: bool = True                 # advisory /lock leases
    lock_ttl: int = 300                # seconds a lock survives by default
    jobs: bool = True                  # /jobs: a queue that survives a restart
    job_lease: int = 300               # default lease on a claimed job
    max_per_agent: int = 0             # concurrent /exec per agent; 0 = no limit
    min_free_mb: int = 0               # refuse writes below this much free disk
    backup_keep: int = 5               # backups kept per workspace
    plugins_file: Path | None = None   # FOLDERHOST_PLUGINS: extra declared tools
    profile: str = "personal"          # personal | shared | hardened
    allow_elevated: bool = False       # personal profile, running privileged
    uploads: bool = True               # resumable chunked uploads
    upload_ttl: int = 86_400           # seconds an abandoned upload survives
    browser: str = ""                  # FOLDERHOST_BROWSER: path to Edge/Chrome
    oauth_redirect_uris: tuple[str, ...] = ()   # PKCE clients: id=url or url
    oauth_code_ttl: int = 60            # seconds an authorisation code lives
    mcp_call_timeout: float = 120.0    # seconds an MCP tool call may take
    mcp_cancel_ttl: float = 300.0      # how long a cancelled id is remembered
    max_list_files: int = 20_000
    max_search_files: int = 5_000
    search_budget_s: int = 15
    audit_log: Path | None = None
    audit_max_bytes: int = 10_485_760
    shell: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def isolated(self) -> bool:
        return self.sandbox_resolved != "none"

    @property
    def token_hint(self) -> str:
        if len(self.token) <= 6:
            return "*" * len(self.token)
        return f"{self.token[:3]}…{self.token[-2:]} ({len(self.token)} chars)"


def load_config(root: str | Path | None = None, token: str | None = None,
                host: str | None = None, port: int | None = None) -> Config:
    raw_root = root or os.environ.get("FOLDERHOST_ROOT") or ""
    if not raw_root:
        raise ConfigError(
            "No root folder set. Pass --root /path/to/folder or set FOLDERHOST_ROOT."
        )
    root_path = Path(raw_root).expanduser()
    if not root_path.exists():
        raise ConfigError(f"Root folder does not exist: {root_path}")
    if not root_path.is_dir():
        raise ConfigError(f"Root must be a directory: {root_path}")
    root_path = root_path.resolve()

    raw_token = token or os.environ.get("FOLDERHOST_TOKEN") or ""
    if not raw_token:
        raise ConfigError(
            "No token set. Pass --token or set FOLDERHOST_TOKEN "
            "(generate one with: python -m folderhost token)."
        )
    if len(raw_token) < 12:
        raise ConfigError(
            "FOLDERHOST_TOKEN is too short (min 12 characters). "
            "Generate one with: python -m folderhost token"
        )

    sandbox = (os.environ.get("FOLDERHOST_SANDBOX") or "auto").strip().lower()
    if sandbox not in {"auto", "none", "bwrap"}:
        raise ConfigError("FOLDERHOST_SANDBOX must be 'auto', 'none' or 'bwrap'")
    if sandbox == "bwrap" and not bwrap_available():
        raise ConfigError(
            "FOLDERHOST_SANDBOX=bwrap but bubblewrap is not installed. "
            "Install it (apt install bubblewrap) or set FOLDERHOST_SANDBOX=none."
        )
    resolved = "bwrap" if (sandbox == "bwrap" or (sandbox == "auto" and bwrap_available())) else "none"

    require_sandbox = _bool("FOLDERHOST_REQUIRE_SANDBOX", False)
    if require_sandbox and resolved == "none":
        raise ConfigError(
            "FOLDERHOST_REQUIRE_SANDBOX=1 but no sandbox is available. "
            "On Linux install bubblewrap (apt install bubblewrap); elsewhere use "
            "the Docker image, which is itself the jail."
        )

    audit = os.environ.get("FOLDERHOST_AUDIT_LOG") or ""
    audit_path = Path(audit).expanduser().resolve() if audit else None

    return Config(
        root=root_path,
        token=raw_token,
        host=host or os.environ.get("FOLDERHOST_HOST") or "127.0.0.1",
        port=port or _int("FOLDERHOST_PORT", 8787),
        default_timeout=_int("FOLDERHOST_DEFAULT_TIMEOUT", 60),
        max_timeout=_int("FOLDERHOST_MAX_TIMEOUT", 300),
        max_output=_int("FOLDERHOST_MAX_OUTPUT", 262_144),
        max_read=_int("FOLDERHOST_MAX_READ", 2_097_152),
        max_concurrency=_int("FOLDERHOST_MAX_CONCURRENCY", 2),
        max_file_write=_int("FOLDERHOST_MAX_FILE_WRITE", 8_388_608),
        sandbox=sandbox,
        sandbox_resolved=resolved,
        sandbox_net=_bool("FOLDERHOST_SANDBOX_NET", True),
        require_sandbox=require_sandbox,
        allow_delete=_bool("FOLDERHOST_ALLOW_DELETE", True),
        trust_proxy=_bool("FOLDERHOST_TRUST_PROXY", False),
        docs=_bool("FOLDERHOST_DOCS", False),
        allow_ips=_csv("FOLDERHOST_ALLOW_IPS"),
        security_headers=_bool("FOLDERHOST_SECURITY_HEADERS", True),
        allow_spawn=_bool("FOLDERHOST_ALLOW_SPAWN", False),
        max_processes=_int("FOLDERHOST_MAX_PROCESSES", 5),
        spawn_ttl=_int("FOLDERHOST_SPAWN_TTL", 3_600),
        spawn_log_bytes=_int("FOLDERHOST_SPAWN_LOG_BYTES", 1_048_576),
        approvals=_bool("FOLDERHOST_APPROVALS", True),
        approve_routes=_csv("FOLDERHOST_APPROVE_ROUTES") or ("spawn", "delete"),
        approval_timeout=_int("FOLDERHOST_APPROVAL_TIMEOUT", 120),
        approval_default=(os.environ.get("FOLDERHOST_APPROVAL_DEFAULT") or "deny").strip().lower(),
        approve_cmds=_csv("FOLDERHOST_APPROVE_CMDS"),
        deny_cmds=_csv("FOLDERHOST_DENY_CMDS"),
        approval_ips=_csv("FOLDERHOST_APPROVAL_IPS"),
        ui=_bool("FOLDERHOST_UI", True),
        named_tokens=_csv("FOLDERHOST_TOKENS"),
        token_ttl=_int("FOLDERHOST_TOKEN_TTL", 0, minimum=0),
        workspaces_file=_workspaces_path(os.environ.get("FOLDERHOST_WORKSPACES")),
        mcp=_bool("FOLDERHOST_MCP", True),
        oauth_clients=_csv("FOLDERHOST_OAUTH_CLIENTS"),
        oauth_ttl=_int("FOLDERHOST_OAUTH_TTL", 3_600),
        public_url=(os.environ.get("FOLDERHOST_PUBLIC_URL") or "").strip(),
        trash=_bool("FOLDERHOST_TRASH", True),
        history=_bool("FOLDERHOST_HISTORY", True),
        history_keep=_int("FOLDERHOST_HISTORY_KEEP", 10),
        locks=_bool("FOLDERHOST_LOCKS", True),
        lock_ttl=_int("FOLDERHOST_LOCK_TTL", 300),
        jobs=_bool("FOLDERHOST_JOBS", True),
        job_lease=_int("FOLDERHOST_JOB_LEASE", 300),
        max_per_agent=_int("FOLDERHOST_MAX_PER_AGENT", 0, minimum=0),
        min_free_mb=_int("FOLDERHOST_MIN_FREE_MB", 0, minimum=0),
        backup_keep=_int("FOLDERHOST_BACKUP_KEEP", 5, minimum=1),
        plugins_file=_optional_path(os.environ.get("FOLDERHOST_PLUGINS")),
        profile=(os.environ.get("FOLDERHOST_PROFILE") or "personal").strip().lower(),
        allow_elevated=_bool("FOLDERHOST_ALLOW_ELEVATED", False),
        uploads=_bool("FOLDERHOST_UPLOADS", True),
        upload_ttl=_int("FOLDERHOST_UPLOAD_TTL", 86_400, minimum=60),
        browser=resolve_browser(os.environ.get("FOLDERHOST_BROWSER")),
        oauth_redirect_uris=_csv("FOLDERHOST_OAUTH_REDIRECT_URIS"),
        oauth_code_ttl=_int("FOLDERHOST_OAUTH_CODE_TTL", 60, minimum=10),
        mcp_call_timeout=float(_int("FOLDERHOST_MCP_CALL_TIMEOUT", 120, minimum=5)),
        mcp_cancel_ttl=float(_int("FOLDERHOST_MCP_CANCEL_TTL", 300, minimum=10)),
        max_list_files=_int("FOLDERHOST_MAX_LIST_FILES", 20_000),
        max_search_files=_int("FOLDERHOST_MAX_SEARCH_FILES", 5_000),
        search_budget_s=_int("FOLDERHOST_SEARCH_BUDGET_S", 15),
        audit_log=audit_path,
        audit_max_bytes=_int("FOLDERHOST_AUDIT_MAX_BYTES", 10_485_760),
        shell=os.environ.get("FOLDERHOST_SHELL") or None,
    )


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)
