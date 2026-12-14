"""Model Context Protocol over Streamable HTTP.

The stdio bridge at ``mcp_server.py`` runs on the client's machine and talks to
the REST API.  This serves the same protocol from the API itself, so a remote
agent — Claude, Cursor, or anything else that speaks MCP over HTTP — can point
at the tunnel URL and get the same tools without installing anything.

The transport is deliberately the simple half of the specification: a POST
carries one JSON-RPC request and the response comes back in the same
connection.  No server-sent event stream, no resumability, no session ids.  A
client that insists on SSE gets ``405`` with ``Allow: POST`` rather than a
stream that never sends anything.

Tool calls are proxied to the REST API over loopback rather than reimplemented
here.  That keeps one implementation of every operation, one capability check,
and one audit record — and it means a tool can never drift from the route it
claims to call.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .mcp_tools import PROTOCOL_VERSION, ROUTES, TOOLS

#: JSON-RPC 2.0 error codes this server can produce.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class McpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class McpHttp:
    """Handles one JSON-RPC message at a time."""

    def __init__(self, base_url: str, version: str, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.version = version
        self.timeout = timeout
        #: How a tool reaches the REST API.  A test swaps this for a stub; the
        #: server uses the loopback HTTP call below.
        self.poster = self._post

    # ------------------------------------------------------------------ entry
    def handle(self, body: dict, token: str) -> dict | None:
        """Return the JSON-RPC response, or None for a notification."""
        if not isinstance(body, dict):
            raise McpError(INVALID_REQUEST, "a single JSON-RPC object is required")
        if body.get("jsonrpc") != "2.0":
            raise McpError(INVALID_REQUEST, "jsonrpc must be \"2.0\"")

        method = body.get("method")
        msg_id = body.get("id")
        params = body.get("params") or {}
        if not isinstance(method, str):
            raise McpError(INVALID_REQUEST, "method must be a string")
        if params is not None and not isinstance(params, dict):
            raise McpError(INVALID_PARAMS, "params must be an object")

        # A notification has no id and gets no body back.
        if msg_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            return self._ok(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "folderhost", "version": self.version},
            })
        if method == "ping":
            return self._ok(msg_id, {})
        if method == "tools/list":
            return self._ok(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._ok(msg_id, self._call(params, token))
        raise McpError(METHOD_NOT_FOUND, f"method not found: {method}")

    # ------------------------------------------------------------------ tools
    def _call(self, params: dict, token: str) -> dict:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str):
            raise McpError(INVALID_PARAMS, "tools/call needs a tool name")
        if not isinstance(arguments, dict):
            raise McpError(INVALID_PARAMS, "arguments must be an object")
        route = ROUTES.get(name)
        if route is None:
            raise McpError(INVALID_PARAMS, f"unknown tool: {name}")
        try:
            result = self.poster(route, arguments, token)
        except Exception as exc:  # noqa: BLE001 - a tool failure is not a crash
            return {"content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True}
        return {"content": [{"type": "text",
                             "text": json.dumps(result, indent=2, ensure_ascii=False)}]}

    def _post(self, route: str, payload: dict, token: str):
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + route,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except (ValueError, AttributeError):
                pass
            raise McpError(INTERNAL_ERROR, f"HTTP {exc.code} from {route}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise McpError(INTERNAL_ERROR, f"{route} unreachable: {exc.reason}") from exc

    # ------------------------------------------------------------------ shape
    @staticmethod
    def _ok(msg_id, result) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def error(msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": code, "message": message}}
