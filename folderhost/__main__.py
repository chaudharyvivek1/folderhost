"""Command line entry point: ``python -m folderhost``."""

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
        prog="folderhost",
        description="Expose one folder over HTTP with a token, for a remote AI agent.",
    )
    parser.add_argument("--version", action="version", version=f"folderhost {VERSION}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("up", help="start everything: server + Cloudflare tunnel, then print URL and password (recommended)")
    sub.add_parser("doctor", help="print a health report (no password) that is safe to paste")
    sub.add_parser("rotate", help="write a new password into .env without printing it")
    sub.add_parser("demo", help="prove an agent can write, run and debug a file through the API")

    page = sub.add_parser("page", help="write a ready-made index.html into a folder")
    page.add_argument("folder")
    page.add_argument("--force", action="store_true", help="replace an existing index.html")

    share = sub.add_parser("share", help="serve a folder over a tunnel, no password (a page, a report)")
    share.add_argument("folder", help="the folder to publish")
    share.add_argument("--port", type=int, default=8000)
    share.add_argument("--cloudflared", help="path to cloudflared(.exe)")
    share.add_argument("--force", action="store_true",
                       help="publish even if the folder holds .env or .folderhost")

    serve = sub.add_parser("serve", help="start the HTTP API only (default command)")
    serve.add_argument("--root", help="the only folder the API may touch")
    serve.add_argument("--token", help="shared secret (or set FOLDERHOST_TOKEN)")
    serve.add_argument("--host", default=None, help="bind address (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=None, help="bind port (default 8787)")
    serve.add_argument("--log-level", default="info")

    token_parser = sub.add_parser("token", help="print the password from .env")
    token_parser.add_argument("--new", action="store_true",
                              help="print a fresh random password instead (not saved)")
    sub.add_parser("check", help="validate the configuration and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # The friendly front door: server + tunnel + URL + token + a live test.
    if argv and argv[0] in {"up", "start"}:
        from .launcher import main as launcher_main
        return launcher_main(argv[1:])

    if argv and argv[0] == "demo":
        from .launcher import main as launcher_main
        return launcher_main(["--demo", *argv[1:]])

    if argv and argv[0] == "page":
        from .launcher import main as launcher_main
        return launcher_main(["--page", *argv[1:]])

    if argv and argv[0] == "share":
        from .launcher import main as launcher_main
        return launcher_main(["--share", *argv[1:]])

    if argv and argv[0] == "rotate":
        from .launcher import rotate_token
        return rotate_token(show="--show" in argv)

    if argv and argv[0] == "doctor":
        from .doctor import main as doctor_main
        return doctor_main(argv[1:])

    if not argv:
        argv = ["serve"]
    elif argv[0].startswith("-") and argv[0] not in {"--version", "-h", "--help"}:
        argv = ["serve", *argv]

    args = _parser().parse_args(argv)

    if args.command == "token":
        if getattr(args, "new", False):
            print(generate_token())
            return 0
        from . import envfile
        from .launcher import ENV_PATH

        values = envfile.read(ENV_PATH)
        token = values.get("FOLDERHOST_TOKEN", "")
        if not token:
            print(f"No FOLDERHOST_TOKEN in {ENV_PATH}.", file=sys.stderr)
            print("Create one with:  python -m folderhost up", file=sys.stderr)
            return 2
        print(token)
        return 0

    try:
        config = load_config(
            root=getattr(args, "root", None),
            token=getattr(args, "token", None),
            host=getattr(args, "host", None),
            port=getattr(args, "port", None),
        )
    except ConfigError as exc:
        print(f"folderhost: {exc}", file=sys.stderr)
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
    print(f"  sandbox  : {config.sandbox_resolved}" + (
        " (terminal confined to the folder)" if config.isolated
        else " (NOT confined: commands run as you, anywhere)"))
    print(f"  token    : {config.token_hint}")
    if not config.isolated:
        print("  WARNING  : FOLDERHOST_SANDBOX is 'none'. The API cannot name a path"
              " outside the root, but a shell command can still read your files.\n"
              "             Install bubblewrap (Linux) or use the Docker image for a"
              " real jail, or set FOLDERHOST_REQUIRE_SANDBOX=1 to refuse this.",
              file=sys.stderr)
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
