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

Three conformance points live here rather than in the route that calls this
class, so they hold on every transport and can be tested without a server:

``initialize``
    The client proposes a ``protocolVersion``; the server answers with that
    version when it knows it, and with the newest version it does know
    otherwise.  It never errors on a version — an unknown version is not a
    malformed request, it is a client from a different year.

``tools/call`` cancellation
    A caller may pass ``is_cancelled`` — an :class:`asyncio.Event`, a
    :class:`threading.Event`, or any zero-argument callable returning a bool —
    and this stops waiting for the proxied HTTP call the moment it flips,
    answering ``{"isError": true, "content": [{"text": "cancelled"}]}``.  A
    ``notifications/cancelled`` message does the same thing by request id.

``tools/list`` filtering
    Given the capabilities the caller actually holds, only the tools whose
    route needs one of them are returned.  The mapping is read from
    :data:`folderhost.auth.ROUTE_CAPABILITY`, so a tool cannot be listed under
    a capability its route does not enforce.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable, Mapping

from .auth import ROUTE_CAPABILITY
from .mcp_tools import PROTOCOL_VERSION, ROUTES, TOOLS

#: JSON-RPC 2.0 error codes this server can produce.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# --------------------------------------------------------------------------- #
# protocol versions
# --------------------------------------------------------------------------- #

#: Every MCP revision this server can answer in, oldest first.  The last entry
#: is what an unknown or absent client version is answered with.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
)

#: The newest revision in :data:`SUPPORTED_PROTOCOL_VERSIONS`.
LATEST_PROTOCOL_VERSION: str = SUPPORTED_PROTOCOL_VERSIONS[-1]

#: The revision this server used before negotiation existed.  Kept exported
#: because ``mcp_tools.PROTOCOL_VERSION`` is what the stdio bridge announces
#: and something outside this module may still compare against it.
LEGACY_PROTOCOL_VERSION = PROTOCOL_VERSION

# --------------------------------------------------------------------------- #
# capabilities
# --------------------------------------------------------------------------- #

#: Capability names the REST layer enforces, per ``auth.ROUTE_CAPABILITY``.
ROUTE_CAPABILITIES: frozenset[str] = frozenset(ROUTE_CAPABILITY.values())

#: The coarse names an MCP client is likely to ask about, mapped onto the
#: finer-grained capabilities the routes actually check.  ``admin`` is the
#: umbrella for everything a ``developer`` may not do; the REST names are
#: accepted too, so a caller that already speaks them loses nothing.
CAPABILITY_ALIASES: Mapping[str, frozenset[str]] = {
    "read": frozenset({"read"}),
    "write": frozenset({"write"}),
    "exec": frozenset({"exec"}),
    "admin": frozenset({"process", "delete", "approve"}),
    "process": frozenset({"process"}),
    "delete": frozenset({"delete"}),
    "approve": frozenset({"approve"}),
}


def expand_capabilities(capabilities: Iterable[str] | str | None) -> frozenset[str]:
    """Turn a caller's capability names into the set the routes check.

    ``{"read", "admin"}`` becomes ``{"read", "process", "delete", "approve"}``.
    An unknown name is kept as written: if a route ever needs a capability this
    table has not heard of, passing it through filters nothing away by
    accident.  ``None`` means "no filtering" and is handled by the caller.
    """
    if capabilities is None:
        return frozenset()
    if isinstance(capabilities, str):
        capabilities = (capabilities,)
    expanded: set[str] = set()
    for raw in capabilities:
        name = str(raw).strip().lower()
        if not name:
            continue
        expanded.update(CAPABILITY_ALIASES.get(name, frozenset({name})))
    return frozenset(expanded)


def tool_capability(name: str) -> str | None:
    """The capability a tool's route requires, or None when it is unknown.

    Read live from ``ROUTES`` and ``auth.ROUTE_CAPABILITY`` rather than cached,
    so a tool table that grows at runtime (plugins do) is never filtered
    against a stale map.  A route with no entry in ``ROUTE_CAPABILITY`` is
    unknown by definition and the tool is omitted.
    """
    route = ROUTES.get(name)
    if route is None:
        return None
    return ROUTE_CAPABILITY.get(route)


def capability_map() -> dict[str, str | None]:
    """Every tool name mapped to the capability its route requires."""
    return {name: tool_capability(name) for name in ROUTES}


def tools_for_capabilities(capabilities: Iterable[str] | str | None) -> list[dict]:
    """The subset of :data:`folderhost.mcp_tools.TOOLS` a caller may see.

    With ``capabilities=None`` every tool is returned, which is what a caller
    that has already been authorised against the whole table expects.  With a
    set — even an empty one — only tools whose route needs one of those
    capabilities survive, and a tool on a route nobody has classified is
    dropped rather than guessed at.
    """
    if capabilities is None:
        return list(TOOLS)
    allowed = expand_capabilities(capabilities)
    kept = []
    for tool in TOOLS:
        name = tool.get("name")
        capability = tool_capability(str(name)) if isinstance(name, str) else None
        if capability is not None and capability in allowed:
            kept.append(tool)
    return kept


# --------------------------------------------------------------------------- #
# cancellation
# --------------------------------------------------------------------------- #

#: How often the waiting side looks at the cancellation signal.  Small enough
#: that a disconnect is noticed promptly, large enough not to spin.
CANCEL_POLL_S = 0.05

#: How long a cancelled request id is remembered.  A client cancels a request
#: that is already in flight; after this long the id cannot refer to anything
#: this process is still working on.
CANCEL_TTL_S = 300.0


def cancelled_result(text: str = "cancelled") -> dict:
    """The tool result a cancelled call returns.

    Shaped like any other tool failure — ``isError`` with the reason in the
    content — because a cancellation is "the call did not produce an answer",
    not "your JSON-RPC request was malformed".
    """
    return {"isError": True, "content": [{"type": "text", "text": text}]}


class CancelledRequests:
    """Request ids a client has cancelled, with a TTL.

    Bounded by time rather than by count: an id is forgotten a fixed interval
    after it was cancelled, so a client that cancels and never calls again
    leaves nothing behind.  Thread-safe, because ``handle`` runs in a worker
    thread while a route may record a cancellation from the loop.
    """

    def __init__(self, ttl_s: float = CANCEL_TTL_S, clock: Callable[[], float] | None = None) -> None:
        self.ttl_s = max(0.0, float(ttl_s))
        self._clock = clock or time.monotonic
        self._ids: dict[Any, float] = {}
        self._lock = threading.Lock()

    def cancel(self, request_id: Any) -> None:
        if request_id is None:
            return
        with self._lock:
            self._prune()
            self._ids[request_id] = self._clock() + self.ttl_s

    def is_cancelled(self, request_id: Any) -> bool:
        if request_id is None:
            return False
        with self._lock:
            self._prune()
            return request_id in self._ids

    def clear(self) -> None:
        with self._lock:
            self._ids.clear()

    def __len__(self) -> int:
        with self._lock:
            self._prune()
            return len(self._ids)

    def __contains__(self, request_id: Any) -> bool:
        return self.is_cancelled(request_id)

    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, expiry in self._ids.items() if expiry <= now]:
            self._ids.pop(key, None)


class McpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class McpHttp:
    """Handles one JSON-RPC message at a time."""

    def __init__(self, base_url: str, version: str, timeout: float = 120.0,
                 *, call_timeout_s: float | None = None,
                 cancel_ttl_s: float = CANCEL_TTL_S,
                 cancel_poll_s: float = CANCEL_POLL_S) -> None:
        self.base_url = base_url.rstrip("/")
        self.version = version
        self.timeout = timeout
        #: How long a single ``tools/call`` may wait before it is abandoned.
        #: Defaults to the HTTP timeout: one number for "the call took too
        #: long" is easier to explain than two.
        self.call_timeout_s = float(timeout if call_timeout_s is None else call_timeout_s)
        self.cancel_poll_s = max(0.001, float(cancel_poll_s))
        #: Request ids cancelled through ``notifications/cancelled``.
        self.cancelled = CancelledRequests(ttl_s=cancel_ttl_s)
        #: How a tool reaches the REST API.  A test swaps this for a stub; the
        #: server uses the loopback HTTP call below.
        self.poster = self._post

    # ------------------------------------------------------------------ entry
    def handle(self, body: dict, token: str, is_cancelled=None,
               capabilities: Iterable[str] | str | None = None) -> dict | None:
        """Return the JSON-RPC response, or None for a notification.

        ``is_cancelled`` is optional and only consulted for ``tools/call``:
        an event, or a callable returning a bool.  ``capabilities`` is optional
        and only consulted for ``tools/list`` and ``tools/call``: the
        capabilities the caller holds, or None for "no filtering".
        """
        return self._dispatch(body, token, is_cancelled, capabilities, self._call)

    async def ahandle(self, body: dict, token: str, is_cancelled=None,
                      capabilities: Iterable[str] | str | None = None) -> dict | None:
        """The async twin of :meth:`handle`, for a route that has a loop.

        Same contract, but a cancellation signal is awaited natively, so an
        async predicate (``request.is_disconnected``) is honoured without a
        thread polling a flag.  The proxied call itself still runs in a worker
        thread, because ``urllib`` blocks.
        """
        method = body.get("method") if isinstance(body, dict) else None
        if not isinstance(body, dict) or method != "tools/call":
            # Everything else is cheap and synchronous; no need to watch it.
            return await asyncio.to_thread(
                self._dispatch, body, token, None, capabilities, self._call)
        return await self._dispatch_async(body, token, is_cancelled, capabilities)

    # ------------------------------------------------------------------ shapes
    def _dispatch(self, body, token, is_cancelled, capabilities, caller) -> dict | None:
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

        # A client that gives up on a request tells us so with a notification.
        # Recording it is the whole effect: the id is remembered so a
        # tools/call carrying it stops waiting, and the client gets no body.
        if method == "notifications/cancelled":
            request_id = params.get("requestId") if isinstance(params, dict) else None
            self.cancelled.cancel(request_id)
            return None

        # A notification has no id and gets no body back.
        if msg_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            return self._ok(msg_id, {
                "protocolVersion": self.negotiate(params),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "folderhost", "version": self.version},
            })
        if method == "ping":
            return self._ok(msg_id, {})
        if method == "tools/list":
            return self._ok(msg_id, {"tools": tools_for_capabilities(capabilities)})
        if method == "tools/call":
            return self._ok(msg_id, caller(params, token, is_cancelled,
                                           capabilities, msg_id))
        raise McpError(METHOD_NOT_FOUND, f"method not found: {method}")

    async def _dispatch_async(self, body, token, is_cancelled, capabilities) -> dict:
        # Reuse the synchronous parse and validation, but stop before the call.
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

        route, arguments = self._prepare(params, capabilities)
        result = await self._acall(route, arguments, token, is_cancelled, msg_id)
        return self._ok(msg_id, result)

    @staticmethod
    def negotiate(params: Mapping[str, Any]) -> str:
        """The protocol version to answer with.

        Echo the client's proposal when it is one this server knows; otherwise
        answer with the newest known version and let the client decide whether
        it can live with that.  A version mismatch is not an error — the
        specification expects the client to disconnect if it cannot.
        """
        proposed = params.get("protocolVersion") if isinstance(params, Mapping) else None
        if isinstance(proposed, str) and proposed in SUPPORTED_PROTOCOL_VERSIONS:
            return proposed
        return LATEST_PROTOCOL_VERSION

    # ------------------------------------------------------------------ tools
    def _prepare(self, params: dict, capabilities) -> tuple[str, dict]:
        """Validate a ``tools/call`` and return the route and its payload."""
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str):
            raise McpError(INVALID_PARAMS, "tools/call needs a tool name")
        if not isinstance(arguments, dict):
            raise McpError(INVALID_PARAMS, "arguments must be an object")
        route = ROUTES.get(name)
        if route is None:
            raise McpError(INVALID_PARAMS, f"unknown tool: {name}")
        if capabilities is not None:
            # A tool filtered out of tools/list is not callable by name either;
            # otherwise the filter would be advisory rather than a boundary.
            allowed = expand_capabilities(capabilities)
            capability = ROUTE_CAPABILITY.get(route)
            if capability is None or capability not in allowed:
                raise McpError(INVALID_PARAMS, f"unknown tool: {name}")
        return route, arguments

    def _call(self, params: dict, token: str, is_cancelled=None,
              capabilities=None, request_id=None) -> dict:
        route, arguments = self._prepare(params, capabilities)
        if self._stop_requested(request_id, is_cancelled):
            return cancelled_result()
        try:
            result = self._guarded_post(route, arguments, token, is_cancelled)
        except Exception as exc:  # noqa: BLE001 - a tool failure is not a crash
            return {"content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True}
        if result is _CANCELLED:
            return cancelled_result()
        return {"content": [{"type": "text",
                             "text": json.dumps(result, indent=2, ensure_ascii=False)}]}

    async def _acall(self, route: str, payload: dict, token: str,
                     is_cancelled, request_id) -> dict:
        if await self._astop_requested(request_id, is_cancelled):
            return cancelled_result()
        work = asyncio.create_task(asyncio.to_thread(self.poster, route, payload, token))
        deadline = time.monotonic() + self.call_timeout_s
        try:
            while not work.done():
                left = deadline - time.monotonic()
                if left <= 0:
                    return cancelled_result(
                        f"cancelled: no answer within {self.call_timeout_s:g}s")
                await asyncio.wait({work}, timeout=min(self.cancel_poll_s, left))
                if work.done():
                    break
                if await self._astop_requested(request_id, is_cancelled):
                    return cancelled_result()
            try:
                result = work.result()
            except Exception as exc:  # noqa: BLE001 - a tool failure is not a crash
                return {"content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True}
        finally:
            if not work.done():  # the abandoned thread finishes on its own
                work.cancel()
        return {"content": [{"type": "text",
                             "text": json.dumps(result, indent=2, ensure_ascii=False)}]}

    # ----------------------------------------------------------- cancellation
    def _guarded_post(self, route: str, payload: dict, token: str, is_cancelled):
        """Call the poster, giving up when the client goes away.

        With no cancellation signal there is nothing to watch, so the call is
        made directly — that keeps the no-cancellation path identical to what
        it was.  With one, the call runs on a daemon thread and this side polls
        the signal; a cancelled call returns :data:`_CANCELLED` and the
        abandoned thread dies when its socket timeout expires.
        """
        if is_cancelled is None:
            return self.poster(route, payload, token)

        box: dict[str, Any] = {}

        def worker() -> None:
            try:
                box["value"] = self.poster(route, payload, token)
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                box["error"] = exc

        thread = threading.Thread(target=worker, name="mcp-call", daemon=True)
        thread.start()
        deadline = time.monotonic() + self.call_timeout_s
        while thread.is_alive():
            thread.join(min(self.cancel_poll_s,
                            max(0.0, deadline - time.monotonic()) or self.cancel_poll_s))
            if not thread.is_alive():
                break
            if self._flag(is_cancelled):
                return _CANCELLED
            if time.monotonic() >= deadline:
                return _CANCELLED
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _stop_requested(self, request_id, is_cancelled) -> bool:
        return (self.cancelled.is_cancelled(request_id)
                or self._flag(is_cancelled))

    async def _astop_requested(self, request_id, is_cancelled) -> bool:
        if self.cancelled.is_cancelled(request_id):
            return True
        return await self._aflag(is_cancelled)

    @staticmethod
    def _flag(source) -> bool:
        """Read a cancellation signal without a loop.

        Accepts a bool, an event with ``is_set`` (:class:`threading.Event` or
        :class:`asyncio.Event`), or a zero-argument callable.  A callable that
        returns an awaitable is driven to completion on a private loop — the
        caller passed an async predicate to the sync entry point, which is a
        reasonable thing to do from a worker thread.
        """
        if source is None or isinstance(source, bool):
            return bool(source)
        if not callable(source):
            is_set = getattr(source, "is_set", None)
            if callable(is_set):
                try:
                    return bool(is_set())
                except Exception:  # noqa: BLE001 - a broken signal is not a cancel
                    return False
            return bool(source)
        try:
            value = source()
        except Exception:  # noqa: BLE001
            return False
        if inspect.isawaitable(value):
            loop = asyncio.new_event_loop()
            try:
                try:
                    return bool(loop.run_until_complete(value))
                except RuntimeError:  # a loop already runs in this thread
                    _close_awaitable(value)
                    return False
            finally:
                loop.close()
        return bool(value)

    @staticmethod
    async def _aflag(source) -> bool:
        if source is None or isinstance(source, bool):
            return bool(source)
        is_set = getattr(source, "is_set", None)
        if not callable(source) and callable(is_set):
            try:
                return bool(is_set())
            except Exception:  # noqa: BLE001
                return False
        if not callable(source):
            return bool(source)
        try:
            value = source()
        except Exception:  # noqa: BLE001
            return False
        if inspect.isawaitable(value):
            try:
                return bool(await value)
            except Exception:  # noqa: BLE001
                return False
        return bool(value)

    # ------------------------------------------------------------------ post
    def _post(self, route: str, payload: dict, token: str):
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + route,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}"},
        )
        timeout = min(self.timeout, self.call_timeout_s) or self.timeout
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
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


#: Sentinel for "this call was abandoned"; never leaves this module.
_CANCELLED = object()


def _close_awaitable(awaitable) -> None:
    """Drop a coroutine we are not going to await, without a warning."""
    close = getattr(awaitable, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001
            pass
