"""Runtime configuration, read from environment variables or CLI flags."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "1.0.0"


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


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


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
    sandbox: str = "none"              # "none" | "bwrap"
    allow_delete: bool = True
    audit_log: Path | None = None
    shell: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def token_hint(self) -> str:
        if len(self.token) <= 6:
            return "*" * len(self.token)
        return f"{self.token[:3]}…{self.token[-2:]} ({len(self.token)} chars)"


def load_config(root: str | Path | None = None, token: str | None = None,
                host: str | None = None, port: int | None = None) -> Config:
    raw_root = root or os.environ.get("FOLDERBOX_ROOT") or ""
    if not raw_root:
        raise ConfigError(
            "No root folder set. Pass --root /path/to/folder or set FOLDERBOX_ROOT."
        )
    root_path = Path(raw_root).expanduser()
    if not root_path.exists():
        raise ConfigError(f"Root folder does not exist: {root_path}")
    if not root_path.is_dir():
        raise ConfigError(f"Root must be a directory: {root_path}")
    root_path = root_path.resolve()

    raw_token = token or os.environ.get("FOLDERBOX_TOKEN") or ""
    if not raw_token:
        raise ConfigError(
            "No token set. Pass --token or set FOLDERBOX_TOKEN "
            "(generate one with: python -m folderbox token)."
        )
    if len(raw_token) < 12:
        raise ConfigError(
            "FOLDERBOX_TOKEN is too short (min 12 characters). "
            "Generate one with: python -m folderbox token"
        )

    sandbox = (os.environ.get("FOLDERBOX_SANDBOX") or "none").strip().lower()
    if sandbox not in {"none", "bwrap"}:
        raise ConfigError("FOLDERBOX_SANDBOX must be 'none' or 'bwrap'")

    audit = os.environ.get("FOLDERBOX_AUDIT_LOG") or ""
    audit_path = Path(audit).expanduser().resolve() if audit else None

    return Config(
        root=root_path,
        token=raw_token,
        host=host or os.environ.get("FOLDERBOX_HOST") or "127.0.0.1",
        port=port or _int("FOLDERBOX_PORT", 8787),
        default_timeout=_int("FOLDERBOX_DEFAULT_TIMEOUT", 60),
        max_timeout=_int("FOLDERBOX_MAX_TIMEOUT", 300),
        max_output=_int("FOLDERBOX_MAX_OUTPUT", 262_144),
        max_read=_int("FOLDERBOX_MAX_READ", 2_097_152),
        max_concurrency=_int("FOLDERBOX_MAX_CONCURRENCY", 2),
        max_file_write=_int("FOLDERBOX_MAX_FILE_WRITE", 8_388_608),
        sandbox=sandbox,
        allow_delete=_bool("FOLDERBOX_ALLOW_DELETE", True),
        audit_log=audit_path,
        shell=os.environ.get("FOLDERBOX_SHELL") or None,
    )


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)
