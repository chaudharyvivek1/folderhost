"""Phase 2: MCP over Streamable HTTP, and the OAuth token endpoint.

Run with: pytest -q
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.mcp_http import McpHttp, McpError

TOKEN = "test-token-1234567890"
ALICE = "alice-token-1234567890"
CLIENT = "cursor-agent"
SECRET = "s3cret-client-value"


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    kwargs.setdefault("named_tokens", (f"alice:{ALICE}:developer",))
    kwargs.setdefault("oauth_clients", (f"{CLIENT}:{SECRET}:developer",))
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


def rpc(client: TestClient, method: str, params=None, msg_id=1, token=TOKEN):
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": msg_id,
                                     "method": method, "params": params or {}},
                       headers=auth(token))


# --------------------------------------------------------------------------- #
# the transport
# --------------------------------------------------------------------------- #
def test_initialize_announces_the_server(root):
    body = rpc(make(root), "initialize").json()
    assert body["jsonrpc"] == "2.0" and body["id"] == 1
    result = body["result"]
    assert result["protocolVersion"]
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "folderhost"
    assert result["serverInfo"]["version"]


def test_a_notification_gets_202_and_no_body(root):
    response = make(root).post("/mcp", json={"jsonrpc": "2.0",
                                             "method": "notifications/initialized"},
                               headers=auth())
    assert response.status_code == 202


def test_ping(root):
    assert rpc(make(root), "ping").json()["result"] == {}


def test_tools_list_carries_every_tool_with_a_schema(root):
    tools = rpc(make(root), "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"run_command", "read_file", "write_file", "spawn_process",
            "patch_file", "lock_path"} <= names
    assert all("inputSchema" in t and "description" in t for t in tools)


def test_an_unknown_method_is_minus_32601(root):
    body = rpc(make(root), "resources/list").json()
    assert body["error"]["code"] == -32601
    assert "method not found" in body["error"]["message"]


def test_bad_json_is_400(root):
    response = make(root).post("/mcp", content=b"{not json",
                               headers={**auth(), "Content-Type": "application/json"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700


def test_a_batch_is_refused_by_name(root):
    response = make(root).post("/mcp", json=[{"jsonrpc": "2.0", "id": 1,
                                              "method": "ping"}], headers=auth())
    assert response.status_code == 400
    assert "batch" in response.json()["error"]["message"]


def test_mcp_needs_a_token(root):
    assert make(root).post("/mcp", json={"jsonrpc": "2.0", "id": 1,
                                         "method": "ping"}).status_code == 401


def test_get_is_405_with_allow(root):
    response = make(root).get("/mcp")
    assert response.status_code == 405
    assert "POST" in response.headers["allow"]


def test_delete_closes_with_204(root):
    assert make(root).delete("/mcp").status_code == 204


def test_mcp_can_be_switched_off(root):
    assert make(root, mcp=False).post("/mcp", json={"jsonrpc": "2.0", "id": 1,
                                                    "method": "ping"},
                                      headers=auth()).status_code == 404


# --------------------------------------------------------------------------- #
# tool calls
# --------------------------------------------------------------------------- #
def test_a_tool_call_proxies_to_the_route_and_wraps_the_result(root):
    client = make(root)
    seen = {}

    def fake_poster(route, payload, token):
        seen.update(route=route, payload=payload, token=token)
        return {"path": "hello.txt", "content": "hello\n"}

    client.app.state.mcp.poster = fake_poster
    body = rpc(client, "tools/call", {"name": "read_file",
                                      "arguments": {"path": "hello.txt"}}).json()
    assert seen == {"route": "/read", "payload": {"path": "hello.txt"},
                    "token": TOKEN}
    content = body["result"]["content"]
    assert content[0]["type"] == "text"
    assert json.loads(content[0]["text"])["content"] == "hello\n"
    assert "isError" not in body["result"]


def test_an_unknown_tool_is_minus_32602(root):
    body = rpc(make(root), "tools/call", {"name": "drop_database",
                                          "arguments": {}}).json()
    assert body["error"]["code"] == -32602
    assert "unknown tool" in body["error"]["message"]


def test_a_tool_failure_comes_back_as_is_error(root):
    client = make(root)

    def angry(route, payload, token):
        raise McpError(-32603, "HTTP 403 from /read: alice (viewer) cannot read")

    client.app.state.mcp.poster = angry
    body = rpc(client, "tools/call", {"name": "read_file",
                                      "arguments": {"path": "hello.txt"}}).json()
    assert body["result"]["isError"] is True
    assert "HTTP 403" in body["result"]["content"][0]["text"]


# --------------------------------------------------------------------------- #
# OAuth
# --------------------------------------------------------------------------- #
def test_client_credentials_issue_a_working_token(root):
    client = make(root)
    issued = client.post("/oauth/token", data={"grant_type": "client_credentials",
                                               "client_id": CLIENT,
                                               "client_secret": SECRET}).json()
    assert issued["token_type"] == "Bearer"
    assert issued["expires_in"] > 0
    token = issued["access_token"]

    # the token is a real credential, not decoration
    assert client.post("/read", json={"path": "hello.txt"},
                       headers=auth(token)).status_code == 200
    # and it carries the client's role
    assert client.post("/delete", json={"path": "hello.txt"},
                       headers=auth(token)).status_code == 403


def test_a_wrong_secret_is_invalid_client(root):
    response = make(root).post("/oauth/token", data={"grant_type": "client_credentials",
                                                     "client_id": CLIENT,
                                                     "client_secret": "nope"})
    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


def test_an_unknown_client_is_invalid_client(root):
    response = make(root).post("/oauth/token", data={"grant_type": "client_credentials",
                                                     "client_id": "nobody",
                                                     "client_secret": SECRET})
    assert response.status_code == 401


def test_only_client_credentials_is_supported(root):
    response = make(root).post("/oauth/token", data={"grant_type": "password",
                                                     "client_id": CLIENT,
                                                     "client_secret": SECRET})
    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"


def test_oauth_can_be_switched_off(root):
    client = make(root, oauth_clients=())
    assert client.post("/oauth/token", data={"grant_type": "client_credentials",
                                             "client_id": CLIENT,
                                             "client_secret": SECRET}).status_code == 404


def test_metadata_describes_only_what_exists(root):
    body = make(root, public_url="https://box.example.com").get(
        "/.well-known/oauth-authorization-server").json()
    assert body["issuer"] == "https://box.example.com"
    assert body["token_endpoint"] == "https://box.example.com/oauth/token"
    assert body["grant_types_supported"] == ["client_credentials"]
    assert "viewer" in body["scopes_supported"]


def test_an_issued_token_expires(root):
    client = make(root, oauth_ttl=1)
    token = client.post("/oauth/token", data={"grant_type": "client_credentials",
                                              "client_id": CLIENT,
                                              "client_secret": SECRET}).json()["access_token"]
    assert client.post("/read", json={"path": "hello.txt"},
                       headers=auth(token)).status_code == 200
    time.sleep(1.1)
    assert client.post("/read", json={"path": "hello.txt"},
                       headers=auth(token)).status_code == 401


# --------------------------------------------------------------------------- #
# end to end over a real socket
# --------------------------------------------------------------------------- #
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_real_mcp_client_can_call_a_real_tool(root):
    """The loopback proxy, exercised against a listening server."""
    import uvicorn

    port = free_port()
    cfg = Config(root=root, token=TOKEN, port=port, approvals=False)
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1",
                                           port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(60):
        time.sleep(0.1)
        if server.started:
            break
    assert server.started, "the test server never came up"

    try:
        mcp = McpHttp(f"http://127.0.0.1:{port}", "1.9.0")
        listing = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, TOKEN)
        assert len(listing["result"]["tools"]) >= 15

        called = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "read_file",
                                        "arguments": {"path": "hello.txt"}}}, TOKEN)
        assert json.loads(called["result"]["content"][0]["text"])["content"] == "hello\n"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
