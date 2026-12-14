"""Phase 12: MCP conformance — version negotiation, PKCE, cancellation, filtering.

Three things are tested here that the Phase 2 suite could not test, because
they did not exist yet:

1. ``initialize`` echoes a protocol version the client proposes and falls back
   to the newest one it knows, without erroring.
2. ``tools/list`` returns only the tools whose route needs a capability the
   caller holds.
3. ``tools/call`` stops waiting when the client goes away, whether that is a
   cancelled event, a cancelled callable, or a ``notifications/cancelled``
   message — and the authorization-code + PKCE grant that lets a client that
   will not send a secret obtain a token at all.

Run with: pytest -q
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import threading
import time

import pytest

from folderhost import approvals, mcp_auth
from folderhost.approvals import ApprovalQueue
from folderhost.auth import ROUTE_CAPABILITY
from folderhost.mcp_auth import (
    ACCESS_DENIED,
    DEFAULT_CODE_TTL_S,
    INVALID_GRANT,
    INVALID_REQUEST,
    SUPPORTED_CODE_CHALLENGE_METHODS,
    SUPPORTED_RESPONSE_TYPES,
    UNSUPPORTED_RESPONSE_TYPE,
    AuthorizationError,
    AuthorizationServer,
    pkce_challenge,
)
from folderhost.mcp_http import (
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    CancelledRequests,
    McpError,
    McpHttp,
    capability_map,
    expand_capabilities,
    tools_for_capabilities,
)
from folderhost.mcp_tools import ROUTES, TOOLS
from folderhost.oauth import OAuthIssuer

TOKEN = "test-token-1234567890"
CLIENT = "cursor-agent"
SECRET = "s3cret-client-value"
REDIRECT = "https://client.example/callback"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def make_mcp(**kwargs) -> McpHttp:
    """An McpHttp that never touches a socket unless a test stubs the poster."""
    return McpHttp("http://127.0.0.1:1", "1.18.0", **kwargs)


def rpc(mcp: McpHttp, method: str, params=None, msg_id=1, token=TOKEN, **kwargs):
    return mcp.handle({"jsonrpc": "2.0", "id": msg_id, "method": method,
                       "params": params or {}}, token, **kwargs)


def verifier() -> str:
    return secrets.token_urlsafe(48)


def challenge_for(verifier_value: str) -> str:
    return base64.urlsafe_b64encode(
        hashlib.sha256(verifier_value.encode("ascii")).digest()).rstrip(b"=").decode()


def authorize_params(v: str, **overrides) -> dict:
    params = {
        "response_type": "code",
        "client_id": CLIENT,
        "redirect_uri": REDIRECT,
        "state": "the-client-state",
        "code_challenge": challenge_for(v),
        "code_challenge_method": "S256",
    }
    params.update(overrides)
    return params


def code_from(url: str) -> str:
    from urllib.parse import parse_qs, urlsplit
    return parse_qs(urlsplit(url).query)["code"][0]


def make_server(approval=None, **kwargs) -> tuple[AuthorizationServer, OAuthIssuer]:
    issuer = OAuthIssuer((f"{CLIENT}:{SECRET}:developer",),
                         ttl_s=kwargs.pop("token_ttl", 3600))
    kwargs.setdefault("redirect_uris", [f"{CLIENT}={REDIRECT}"])
    server = AuthorizationServer(
        issuer,
        request_approval=(lambda summary: True) if approval is None else approval,
        **kwargs,
    )
    return server, issuer


def issue_code(server: AuthorizationServer, v: str, **overrides) -> str:
    url = asyncio.run(server.authorize(authorize_params(v, **overrides)))
    return code_from(url)


# --------------------------------------------------------------------------- #
# 1. protocol version negotiation
# --------------------------------------------------------------------------- #
def test_every_supported_version_is_echoed():
    for version in SUPPORTED_PROTOCOL_VERSIONS:
        body = rpc(make_mcp(), "initialize", {"protocolVersion": version})
        assert body["result"]["protocolVersion"] == version


def test_an_unknown_version_gets_the_newest_without_an_error():
    body = rpc(make_mcp(), "initialize", {"protocolVersion": "2019-01-01"})
    assert "error" not in body
    assert body["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_a_missing_version_gets_the_newest():
    body = rpc(make_mcp(), "initialize")
    assert body["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_a_non_string_version_gets_the_newest():
    body = rpc(make_mcp(), "initialize", {"protocolVersion": 20250618})
    assert body["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_the_supported_set_is_public_and_ordered():
    assert isinstance(SUPPORTED_PROTOCOL_VERSIONS, tuple)
    assert set(SUPPORTED_PROTOCOL_VERSIONS) == {"2024-11-05", "2025-03-26",
                                                "2025-06-18"}
    assert LATEST_PROTOCOL_VERSION == SUPPORTED_PROTOCOL_VERSIONS[-1]


def test_initialize_still_announces_tools_and_a_name():
    result = rpc(make_mcp(), "initialize", {"protocolVersion": "2025-03-26"})["result"]
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "folderhost"
    assert result["serverInfo"]["version"] == "1.18.0"


def test_negotiate_is_callable_on_its_own():
    assert McpHttp.negotiate({"protocolVersion": "2025-06-18"}) == "2025-06-18"
    assert McpHttp.negotiate({}) == LATEST_PROTOCOL_VERSION
    assert McpHttp.negotiate({"protocolVersion": "nope"}) == LATEST_PROTOCOL_VERSION


# --------------------------------------------------------------------------- #
# 2. tools/list permission filtering
# --------------------------------------------------------------------------- #
def names(mcp: McpHttp, capabilities=None) -> set[str]:
    return {t["name"] for t in rpc(mcp, "tools/list",
                                   capabilities=capabilities)["result"]["tools"]}


def test_no_capabilities_argument_lists_every_tool():
    assert names(make_mcp()) == {t["name"] for t in TOOLS}


def test_read_only_lists_only_read_tools():
    listed = names(make_mcp(), {"read"})
    assert {"read_file", "list_files", "search_files", "stat_path",
            "list_history", "server_info"} <= listed
    assert not {"run_command", "write_file", "patch_file", "spawn_process",
                "restore_path", "revoke_token"} & listed


def test_write_lists_only_write_tools():
    listed = names(make_mcp(), {"write"})
    assert {"write_file", "patch_file", "lock_path", "unlock_path",
            "revert_path"} <= listed
    assert "read_file" not in listed and "run_command" not in listed


def test_exec_lists_the_exec_tools():
    listed = names(make_mcp(), {"exec"})
    assert {"run_command", "job_add", "job_claim", "make_backup"} <= listed
    assert "read_file" not in listed


def test_admin_covers_process_delete_and_approve():
    listed = names(make_mcp(), {"admin"})
    assert {"spawn_process", "kill_process", "read_process_logs",
            "restore_path", "read_audit", "revoke_token"} <= listed
    assert "read_file" not in listed


def test_a_developer_set_matches_what_a_developer_may_call():
    listed = names(make_mcp(), {"read", "write", "exec", "process"})
    assert {"run_command", "read_file", "write_file", "spawn_process"} <= listed
    assert "restore_path" not in listed and "read_audit" not in listed


def test_an_empty_capability_set_lists_nothing():
    assert names(make_mcp(), set()) == set()


def test_a_bare_string_capability_is_accepted():
    assert names(make_mcp(), "read") == names(make_mcp(), {"read"})


def test_an_unknown_capability_name_filters_everything_out():
    assert names(make_mcp(), {"telepathy"}) == set()


def test_a_tool_on_an_unknown_route_is_omitted(monkeypatch):
    monkeypatch.setitem(ROUTES, "phantom_tool", "/nowhere")
    monkeypatch.setattr("folderhost.mcp_http.TOOLS",
                        TOOLS + [{"name": "phantom_tool", "description": "x",
                                  "inputSchema": {"type": "object"}}])
    listed = names(make_mcp(), {"read", "write", "exec", "admin"})
    assert "phantom_tool" not in listed


def test_a_route_with_no_capability_is_omitted(monkeypatch):
    monkeypatch.setitem(ROUTES, "unclassified", "/unclassified")
    monkeypatch.delitem(ROUTE_CAPABILITY, "/unclassified", raising=False)
    monkeypatch.setattr("folderhost.mcp_http.TOOLS",
                        TOOLS + [{"name": "unclassified", "description": "x",
                                  "inputSchema": {"type": "object"}}])
    assert "unclassified" not in names(make_mcp(), {"admin", "read"})


def test_the_capability_map_covers_every_route():
    mapping = capability_map()
    assert set(mapping) == set(ROUTES)
    assert mapping["read_file"] == "read"
    assert mapping["run_command"] == "exec"
    assert mapping["restore_path"] == "delete"


def test_expand_capabilities_translates_admin():
    assert expand_capabilities({"admin"}) == {"process", "delete", "approve"}
    assert expand_capabilities({"READ"}) == {"read"}
    assert expand_capabilities(None) == frozenset()
    assert expand_capabilities({"process"}) == {"process"}


def test_tools_for_capabilities_none_means_no_filtering():
    assert len(tools_for_capabilities(None)) == len(TOOLS)


def test_a_filtered_out_tool_cannot_be_called_by_name():
    mcp = make_mcp()
    called = []
    mcp.poster = lambda route, payload, token: called.append(route) or {}
    with pytest.raises(McpError) as err:
        rpc(mcp, "tools/call", {"name": "run_command", "arguments": {"cmd": "ls"}},
            capabilities={"read"})
    assert err.value.code == -32602
    assert "unknown tool" in err.value.message
    assert called == []


def test_a_permitted_tool_still_calls_with_capabilities_given():
    mcp = make_mcp()
    mcp.poster = lambda route, payload, token: {"ok": route}
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               capabilities={"read"})
    assert json.loads(body["result"]["content"][0]["text"])["ok"] == "/read"


# --------------------------------------------------------------------------- #
# 3. cancellation propagation
# --------------------------------------------------------------------------- #
def test_a_call_cancelled_before_it_starts_never_reaches_the_api():
    mcp = make_mcp()
    called = []
    mcp.poster = lambda route, payload, token: called.append(route) or {}

    def already_cancelled() -> bool:
        return True

    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=already_cancelled)
    assert body["result"] == {"isError": True,
                              "content": [{"type": "text", "text": "cancelled"}]}
    assert called == []


def test_an_asyncio_event_cancels_a_slow_call():
    mcp = make_mcp(cancel_poll_s=0.01)
    flag = asyncio.Event()
    started = threading.Event()

    def slow(route, payload, token):
        started.set()
        time.sleep(2.0)
        return {"never": "reached"}

    mcp.poster = slow

    def cancel_soon() -> None:
        started.wait(1.0)
        flag.set()

    threading.Thread(target=cancel_soon, daemon=True).start()
    began = time.monotonic()
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=flag)
    assert time.monotonic() - began < 1.5
    assert body["result"]["isError"] is True
    assert body["result"]["content"][0]["text"] == "cancelled"


def test_a_threading_event_cancels_a_slow_call():
    mcp = make_mcp(cancel_poll_s=0.01)
    flag = threading.Event()
    started = threading.Event()

    def slow(route, payload, token):
        started.set()
        time.sleep(2.0)
        return {}

    mcp.poster = slow
    threading.Thread(target=lambda: (started.wait(1.0), flag.set()),
                     daemon=True).start()
    began = time.monotonic()
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=flag)
    assert time.monotonic() - began < 1.5
    assert body["result"]["isError"] is True


def test_a_plain_bool_cancels():
    mcp = make_mcp()
    mcp.poster = lambda route, payload, token: {}
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=True)
    assert body["result"]["isError"] is True


def test_notifications_cancelled_marks_the_request_id():
    mcp = make_mcp()
    mcp.poster = lambda route, payload, token: {}
    assert rpc(mcp, "notifications/cancelled", {"requestId": 77}) is None
    assert mcp.cancelled.is_cancelled(77)

    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               msg_id=77)
    assert body["result"]["isError"] is True
    assert body["result"]["content"][0]["text"] == "cancelled"


def test_a_cancelled_id_does_not_touch_another_request():
    mcp = make_mcp()
    mcp.poster = lambda route, payload, token: {"fine": True}
    rpc(mcp, "notifications/cancelled", {"requestId": 1})
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               msg_id=2)
    assert "isError" not in body["result"]


def test_a_notification_without_a_request_id_is_harmless():
    mcp = make_mcp()
    assert rpc(mcp, "notifications/cancelled") is None
    assert len(mcp.cancelled) == 0


def test_cancelled_ids_expire():
    ticks = [100.0]
    store = CancelledRequests(ttl_s=5.0, clock=lambda: ticks[0])
    store.cancel("abc")
    assert store.is_cancelled("abc")
    ticks[0] += 6.0
    assert not store.is_cancelled("abc")
    assert len(store) == 0


def test_a_call_that_outlives_the_timeout_is_abandoned():
    mcp = make_mcp(call_timeout_s=0.2, cancel_poll_s=0.01)
    mcp.poster = lambda route, payload, token: time.sleep(2.0) or {}
    began = time.monotonic()
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=lambda: False)
    assert time.monotonic() - began < 1.5
    assert body["result"]["isError"] is True
    assert "cancelled" in body["result"]["content"][0]["text"]


def test_a_failure_while_watching_for_cancellation_still_reports():
    mcp = make_mcp(cancel_poll_s=0.01)

    def boom(route, payload, token):
        raise ValueError("the API said no")

    mcp.poster = boom
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=lambda: False)
    assert body["result"]["isError"] is True
    assert "the API said no" in body["result"]["content"][0]["text"]


def test_the_uncancelled_path_is_unchanged():
    mcp = make_mcp()
    seen = {}
    mcp.poster = lambda route, payload, token: seen.update(route=route) or {"a": 1}
    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}})
    assert seen["route"] == "/read"
    assert json.loads(body["result"]["content"][0]["text"]) == {"a": 1}
    assert "isError" not in body["result"]


def test_an_async_predicate_is_honoured_by_the_sync_entry_point():
    mcp = make_mcp()

    async def disconnected() -> bool:
        return True

    body = rpc(mcp, "tools/call", {"name": "read_file", "arguments": {"path": "x"}},
               is_cancelled=disconnected)
    assert body["result"]["isError"] is True


# --- the async entry point -------------------------------------------------- #
def test_ahandle_returns_a_normal_result():
    mcp = make_mcp()
    mcp.poster = lambda route, payload, token: {"ok": True}

    async def go():
        return await mcp.ahandle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "read_file",
                                             "arguments": {"path": "x"}}}, TOKEN)

    body = asyncio.run(go())
    assert json.loads(body["result"]["content"][0]["text"]) == {"ok": True}


def test_ahandle_stops_when_an_asyncio_event_is_set():
    mcp = make_mcp(cancel_poll_s=0.01)
    mcp.poster = lambda route, payload, token: time.sleep(2.0) or {}

    async def go():
        flag = asyncio.Event()
        asyncio.get_running_loop().call_later(0.1, flag.set)
        began = time.monotonic()
        body = await mcp.ahandle(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "read_file", "arguments": {"path": "x"}}},
            TOKEN, is_cancelled=flag)
        return body, time.monotonic() - began

    body, elapsed = asyncio.run(go())
    assert elapsed < 1.5
    assert body["result"] == {"isError": True,
                              "content": [{"type": "text", "text": "cancelled"}]}


def test_ahandle_honours_an_async_disconnect_predicate():
    mcp = make_mcp(cancel_poll_s=0.01)
    mcp.poster = lambda route, payload, token: time.sleep(2.0) or {}

    async def is_disconnected() -> bool:
        return True

    async def go():
        return await mcp.ahandle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "read_file", "arguments": {"path": "x"}}},
            TOKEN, is_cancelled=is_disconnected)

    assert asyncio.run(go())["result"]["isError"] is True


def test_ahandle_answers_a_non_tool_method_normally():
    mcp = make_mcp()

    async def go():
        return await mcp.ahandle({"jsonrpc": "2.0", "id": 1, "method": "ping"}, TOKEN)

    assert asyncio.run(go())["result"] == {}


def test_ahandle_reports_a_tool_failure_as_is_error():
    mcp = make_mcp()

    def angry(route, payload, token):
        raise McpError(-32603, "HTTP 403 from /read")

    mcp.poster = angry

    async def go():
        return await mcp.ahandle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "read_file", "arguments": {"path": "x"}}}, TOKEN)

    body = asyncio.run(go())
    assert body["result"]["isError"] is True
    assert "HTTP 403" in body["result"]["content"][0]["text"]


def test_ahandle_still_refuses_an_unknown_method():
    mcp = make_mcp()

    async def go():
        return await mcp.ahandle({"jsonrpc": "2.0", "id": 1,
                                  "method": "resources/list"}, TOKEN)

    with pytest.raises(McpError) as err:
        asyncio.run(go())
    assert err.value.code == -32601


# --------------------------------------------------------------------------- #
# 4. authorization code + PKCE
# --------------------------------------------------------------------------- #
def test_pkce_matches_the_rfc_7636_vector():
    # RFC 7636 Appendix B.
    assert pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == \
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_authorize_returns_a_code_and_the_state():
    server, _ = make_server()
    url = asyncio.run(server.authorize(authorize_params(verifier())))
    assert url.startswith(REDIRECT + "?")
    assert "code=" in url and "state=the-client-state" in url
    assert server.pending_codes() == 1


def test_authorize_keeps_a_query_the_redirect_uri_already_had():
    server, _ = make_server(redirect_uris=[f"{CLIENT}=https://c.example/cb?tenant=7"])
    url = asyncio.run(server.authorize(
        authorize_params(verifier(), redirect_uri="https://c.example/cb?tenant=7")))
    assert "tenant=7" in url and "code=" in url


def test_the_human_is_told_what_they_are_approving():
    seen = []

    def approve(summary: str) -> bool:
        seen.append(summary)
        return True

    server, _ = make_server(approval=approve)
    asyncio.run(server.authorize(authorize_params(verifier())))
    assert len(seen) == 1
    assert CLIENT in seen[0] and REDIRECT in seen[0] and "developer" in seen[0]
    assert SECRET not in seen[0]


def test_an_async_approval_callback_works():
    async def approve(summary: str) -> bool:
        return True

    server, _ = make_server(approval=approve)
    url = asyncio.run(server.authorize(authorize_params(verifier())))
    assert "code=" in url


def test_a_refused_approval_issues_no_code():
    server, _ = make_server(approval=lambda summary: False)
    with pytest.raises(AuthorizationError) as err:
        asyncio.run(server.authorize(authorize_params(verifier())))
    assert err.value.error == ACCESS_DENIED
    assert server.pending_codes() == 0


def test_no_approval_channel_fails_closed():
    server, _ = make_server(approval=None)
    server.request_approval = None
    with pytest.raises(AuthorizationError) as err:
        asyncio.run(server.authorize(authorize_params(verifier())))
    assert err.value.error == ACCESS_DENIED
    assert err.value.status_code == 503
    assert server.pending_codes() == 0


@pytest.mark.parametrize("override,expected", [
    ({"response_type": "token"}, UNSUPPORTED_RESPONSE_TYPE),
    ({"response_type": ""}, UNSUPPORTED_RESPONSE_TYPE),
    ({"code_challenge_method": "plain"}, INVALID_REQUEST),
    ({"code_challenge_method": ""}, INVALID_REQUEST),
    ({"code_challenge": ""}, INVALID_REQUEST),
    ({"client_id": ""}, INVALID_REQUEST),
    ({"client_id": "stranger"}, INVALID_REQUEST),
    ({"redirect_uri": ""}, INVALID_REQUEST),
    ({"redirect_uri": "https://evil.example/cb"}, INVALID_REQUEST),
    ({"state": ""}, INVALID_REQUEST),
])
def test_authorize_refuses_a_bad_request(override, expected):
    server, _ = make_server()
    with pytest.raises(AuthorizationError) as err:
        asyncio.run(server.authorize(authorize_params(verifier(), **override)))
    assert err.value.error == expected
    assert server.pending_codes() == 0


def test_only_s256_is_supported():
    assert SUPPORTED_CODE_CHALLENGE_METHODS == ("S256",)
    assert SUPPORTED_RESPONSE_TYPES == ("code",)


def test_a_redirect_uri_registered_for_another_client_is_refused():
    server, _ = make_server(redirect_uris=["someone-else=https://other.example/cb"])
    with pytest.raises(AuthorizationError) as err:
        asyncio.run(server.authorize(authorize_params(verifier())))
    assert err.value.error == INVALID_REQUEST


def test_a_global_redirect_uri_works_for_any_registered_client():
    server, _ = make_server(redirect_uris=[REDIRECT])
    assert "code=" in asyncio.run(server.authorize(authorize_params(verifier())))


def test_the_exchange_returns_the_same_shape_as_the_issuer():
    server, issuer = make_server()
    v = verifier()
    code = issue_code(server, v)
    issued = server.exchange(code, v, REDIRECT, CLIENT)
    assert set(issued) == set(issuer.issue(CLIENT, SECRET))
    assert issued["token_type"] == "Bearer"
    assert issued["scope"] == "developer"
    assert issued["expires_in"] > 0
    assert issued["access_token"].startswith("fh_")


def test_the_exchanged_token_is_a_real_credential_with_the_client_role():
    server, issuer = make_server()
    v = verifier()
    issued = server.exchange(issue_code(server, v), v, REDIRECT, CLIENT)
    identity = issuer.resolve(issued["access_token"])
    assert identity is not None
    assert identity.name == CLIENT
    assert identity.role == "developer"
    assert identity.can("read") and identity.can("write")


def test_a_wrong_verifier_is_invalid_grant():
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, verifier(), REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT


def test_a_failed_exchange_burns_the_code():
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    with pytest.raises(AuthorizationError):
        server.exchange(code, "wrong-verifier", REDIRECT, CLIENT)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, v, REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT


def test_a_code_is_single_use():
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    server.exchange(code, v, REDIRECT, CLIENT)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, v, REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT
    assert "already been used" in err.value.description


def test_an_unknown_code_is_invalid_grant():
    server, _ = make_server()
    with pytest.raises(AuthorizationError) as err:
        server.exchange("not-a-code", verifier(), REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT


def test_a_code_bound_to_another_redirect_uri_is_refused():
    server, _ = make_server(redirect_uris=[f"{CLIENT}={REDIRECT}|https://client.example/other"])
    v = verifier()
    code = issue_code(server, v)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, v, "https://client.example/other", CLIENT)
    assert err.value.error == INVALID_GRANT


def test_a_code_bound_to_another_client_is_refused():
    issuer = OAuthIssuer((f"{CLIENT}:{SECRET}:developer", "second:s3cret:viewer"))
    server = AuthorizationServer(issuer, request_approval=lambda s: True,
                                 redirect_uris=[f"{CLIENT}={REDIRECT}",
                                                f"second={REDIRECT}"])
    v = verifier()
    url = asyncio.run(server.authorize(authorize_params(v, client_id="second")))
    code = code_from(url)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, v, REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT


def test_a_missing_verifier_does_not_burn_the_code():
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, "", REDIRECT, CLIENT)
    assert err.value.error == INVALID_REQUEST
    # the request was malformed, not the grant — the client may retry
    assert server.exchange(code, v, REDIRECT, CLIENT)["access_token"]


@pytest.mark.parametrize("kwargs", [
    {"code": ""},
    {"redirect_uri": ""},
    {"client_id": ""},
])
def test_an_incomplete_exchange_is_invalid_request(kwargs):
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    call = {"code": code, "code_verifier": v, "redirect_uri": REDIRECT,
            "client_id": CLIENT}
    call.update(kwargs)
    with pytest.raises(AuthorizationError) as err:
        server.exchange(**call)
    assert err.value.error == INVALID_REQUEST


def test_a_code_expires_after_its_ttl():
    ticks = [1000.0]
    server, _ = make_server(clock=lambda: ticks[0], code_ttl_s=60.0)
    v = verifier()
    code = issue_code(server, v)
    ticks[0] += 61.0
    with pytest.raises(AuthorizationError) as err:
        server.exchange(code, v, REDIRECT, CLIENT)
    assert err.value.error == INVALID_GRANT
    assert server.pending_codes() == 0


def test_codes_are_pruned_rather_than_accumulated():
    ticks = [0.0]
    server, _ = make_server(clock=lambda: ticks[0], code_ttl_s=60.0)
    for _ in range(5):
        issue_code(server, verifier())
    assert server.pending_codes() == 5
    ticks[0] += 120.0
    assert server.pending_codes() == 0


def test_the_default_code_lifetime_is_sixty_seconds():
    assert DEFAULT_CODE_TTL_S == 60.0
    server, _ = make_server()
    assert server.code_ttl_s == 60.0


def test_an_error_never_quotes_a_secret():
    server, _ = make_server()
    v = verifier()
    code = issue_code(server, v)
    try:
        server.exchange(code, "the-wrong-verifier-value", REDIRECT, CLIENT)
    except AuthorizationError as exc:
        blob = json.dumps(exc.as_dict())
        assert v not in blob and code not in blob
        assert SECRET not in blob
        assert "the-wrong-verifier-value" not in blob
    else:  # pragma: no cover
        pytest.fail("a wrong verifier was accepted")


def test_error_redirect_carries_the_code_and_state():
    server, _ = make_server()
    params = authorize_params(verifier(), response_type="token")
    url = server.error_redirect(params, AuthorizationError(UNSUPPORTED_RESPONSE_TYPE,
                                                           "no"))
    assert url is not None
    assert "error=unsupported_response_type" in url
    assert "state=the-client-state" in url


def test_error_redirect_refuses_an_unregistered_destination():
    server, _ = make_server()
    params = authorize_params(verifier(), redirect_uri="https://evil.example/cb")
    assert server.error_redirect(params,
                                 AuthorizationError(INVALID_REQUEST, "no")) is None


def test_a_switched_off_server_refuses_both_ends():
    server, _ = make_server(enabled=False)
    with pytest.raises(AuthorizationError) as err:
        asyncio.run(server.authorize(authorize_params(verifier())))
    assert err.value.error == INVALID_REQUEST
    with pytest.raises(AuthorizationError) as err:
        server.exchange("any-code", verifier(), REDIRECT, CLIENT)
    assert err.value.error == INVALID_REQUEST


def test_every_error_code_is_one_of_the_documented_ones():
    assert mcp_auth.ERROR_CODES == {INVALID_REQUEST, INVALID_GRANT,
                                    UNSUPPORTED_RESPONSE_TYPE, ACCESS_DENIED}
    for error in mcp_auth.ERROR_CODES:
        assert AuthorizationError(error).as_dict()["error"] == error
    # "code" is an alias, so both spellings work for a caller
    assert AuthorizationError(INVALID_GRANT).code == INVALID_GRANT


def test_metadata_advertises_the_code_grant_only_when_asked():
    issuer = OAuthIssuer((f"{CLIENT}:{SECRET}:developer",))
    plain = issuer.metadata("https://box.example.com")
    assert plain["grant_types_supported"] == ["client_credentials"]
    assert "authorization_endpoint" not in plain

    both = issuer.metadata("https://box.example.com", authorization_code=True)
    assert both["grant_types_supported"] == ["client_credentials",
                                             "authorization_code"]
    assert both["authorization_endpoint"] == "https://box.example.com/oauth/authorize"
    assert both["code_challenge_methods_supported"] == ["S256"]
    assert both["response_types_supported"] == ["code"]


def test_the_issuer_will_not_mint_for_an_unknown_client():
    issuer = OAuthIssuer((f"{CLIENT}:{SECRET}:developer",))
    assert issuer.issue_for_client("stranger") is None
    assert OAuthIssuer().issue_for_client(CLIENT) is None


# --------------------------------------------------------------------------- #
# the consent step, through the machinery that already exists
# --------------------------------------------------------------------------- #
def consent_queue(**kwargs) -> ApprovalQueue:
    kwargs.setdefault("enabled", True)
    kwargs.setdefault("routes", ("oauth",))
    kwargs.setdefault("timeout_s", 5)
    kwargs.setdefault("default", "deny")
    return ApprovalQueue(**kwargs)


def ask_a_human_through(queue: ApprovalQueue):
    async def ask_a_human(summary: str) -> bool:
        try:
            await queue.gate("oauth", summary, "127.0.0.1")
            return True
        except approvals.Denied:
            return False
    return ask_a_human


def click_when_pending(queue: ApprovalQueue, allow: bool):
    async def click() -> None:
        for _ in range(500):
            pending = queue.pending()
            if pending:
                queue.decide(pending[0]["id"], allow, "127.0.0.1")
                return
            await asyncio.sleep(0.01)
    return click


def test_a_click_in_the_widget_authorises_a_code():
    queue = consent_queue()
    server, _ = make_server(approval=ask_a_human_through(queue))

    async def go():
        clicker = asyncio.create_task(click_when_pending(queue, True)())
        url = await server.authorize(authorize_params(verifier()))
        await clicker
        return url

    url = asyncio.run(go())
    assert "code=" in url
    assert queue.pending() == []


def test_a_denial_in_the_widget_refuses_the_code():
    queue = consent_queue()
    server, _ = make_server(approval=ask_a_human_through(queue))

    async def go():
        clicker = asyncio.create_task(click_when_pending(queue, False)())
        try:
            return await server.authorize(authorize_params(verifier()))
        finally:
            await clicker

    with pytest.raises(AuthorizationError) as err:
        asyncio.run(go())
    assert err.value.error == ACCESS_DENIED
    assert server.pending_codes() == 0


def test_the_pending_request_names_the_client_and_the_role():
    queue = consent_queue()
    server, _ = make_server(approval=ask_a_human_through(queue))

    async def go():
        task = asyncio.create_task(server.authorize(authorize_params(verifier())))
        for _ in range(500):
            pending = queue.pending()
            if pending:
                break
            await asyncio.sleep(0.01)
        seen = dict(pending[0])
        queue.decide(pending[0]["id"], True, "127.0.0.1")
        await task
        return seen

    seen = asyncio.run(go())
    assert seen["route"] == "oauth"
    assert CLIENT in seen["summary"] and REDIRECT in seen["summary"]
    assert SECRET not in seen["summary"]


# --------------------------------------------------------------------------- #
# the whole flow, once, in order
# --------------------------------------------------------------------------- #
def test_an_mcp_client_with_no_secret_can_obtain_a_working_token():
    clicks = []

    def approve(summary: str) -> bool:
        clicks.append(summary)
        return True

    server, issuer = make_server(approval=approve)
    v = verifier()
    url = asyncio.run(server.authorize(authorize_params(v)))
    code = code_from(url)

    issued = server.exchange(code, v, REDIRECT, CLIENT)
    identity = issuer.resolve(issued["access_token"])
    assert identity is not None and identity.role == "developer"
    assert len(clicks) == 1

    # and the token it holds is what tools/list filters on
    listed = {t["name"] for t in tools_for_capabilities(identity.capabilities)}
    assert "read_file" in listed and "write_file" in listed
    assert "restore_path" not in listed
