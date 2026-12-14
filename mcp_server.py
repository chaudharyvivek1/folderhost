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
from pathlib import Path
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))

URL = (os.environ.get("FOLDERHOST_URL") or "http://127.0.0.1:8787").rstrip("/")
TOKEN = os.environ.get("FOLDERHOST_TOKEN") or ""

from folderhost.mcp_tools import PROTOCOL_VERSION, ROUTES, TOOLS  # noqa: E402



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
            "serverInfo": {"name": "folderhost", "version": "1.19.0"},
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
