"""Command line entry point: ``python -m folderbox``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import VERSION, ConfigError, generate_token, load_config

BANNER = """
  ______          _           _                     
 |  ____|        | |         | |                    
 | |__ ___  _ __ | | ___   __| | _____  _____  __   
 |  __/ _ \\| '__|| |/ _ \\ / _` |/ _ \\ \\/ / _ \\ \\ /  
 | | | (_) | |   | | (_) | (_| | (_) |>  < (_) |>  <  
 |_|  \\___/|_|   |_|\\___/ \\__,_|\\___//_/\\_/\\___//_/\\_\\
"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="folderbox",
        description="Expose one folder over HTTP with a token, for a remote AI agent.",
    )
    parser.add_argument("--version", action="version", version=f"folderbox {VERSION}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="start the HTTP API (default command)")
    serve.add_argument("--root", help="the only folder the API may touch")
    serve.add_argument("--token", help="shared secret (or set FOLDERBOX_TOKEN)")
    serve.add_argument("--host", default=None, help="bind address (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=None, help="bind port (default 8787)")
    serve.add_argument("--log-level", default="info")

    sub.add_parser("token", help="print a fresh random token")
    sub.add_parser("check", help="validate the configuration and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["serve"]
    elif argv[0].startswith("-") and argv[0] not in {"--version", "-h", "--help"}:
        argv = ["serve", *argv]

    args = _parser().parse_args(argv)

    if args.command == "token":
        print(generate_token())
        return 0

    try:
        config = load_config(
            root=getattr(args, "root", None),
            token=getattr(args, "token", None),
            host=getattr(args, "host", None),
            port=getattr(args, "port", None),
        )
    except ConfigError as exc:
        print(f"folderbox: {exc}", file=sys.stderr)
        return 2

    if args.command == "check":
        print(json.dumps({
            "ok": True,
            "version": VERSION,
            "root": str(config.root),
            "host": config.host,
            "port": config.port,
            "sandbox": config.sandbox,
            "token": config.token_hint,
            "max_timeout": config.max_timeout,
            "audit_log": str(config.audit_log) if config.audit_log else None,
        }, indent=2))
        return 0

    import uvicorn

    from .api import create_app

    print(BANNER)
    print(f"  root     : {config.root}")
    print(f"  listening: http://{config.host}:{config.port}")
    print(f"  sandbox  : {config.sandbox}")
    print(f"  token    : {config.token_hint}")
    if config.host not in {"127.0.0.1", "localhost", "::1"}:
        print("  WARNING  : bound to a public interface. Put it behind cloudflared "
              "and keep the token secret.", file=sys.stderr)
    print()

    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        log_level=args.log_level,
        access_log=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
