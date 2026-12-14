# MCP over HTTP

folderhost speaks the Model Context Protocol two ways: over stdio, for an agent
running on the same machine, and over Streamable HTTP, for one that does not.

| Transport | Where | For |
|---|---|---|
| stdio | `mcp_server.py` | Claude Desktop, Cursor, Continue — anything that launches a process |
| Streamable HTTP | `POST /mcp` on the tunnel URL | remote agents, and clients that would rather hold a URL than a path |

Both read the same tool table (`folderhost/mcp_tools.py`), so a tool cannot
exist on one transport and not the other.

## Pointing a client at it

```
URL        https://your-tunnel.trycloudflare.com/mcp
Auth       Authorization: Bearer <token>
```

The token is the same one the REST API takes, and the client's role bounds what
the tools can do. A `viewer` token can call `read_file` and `list_files` and
will get `403` from `write_file` — the refusal comes from the route, not from a
second implementation of the rules.

## The transport, precisely

- `POST /mcp` takes **one** JSON-RPC 2.0 message and answers in the same
  connection. Batch arrays are refused with `-32600`.
- A notification — a message with no `id`, such as
  `notifications/initialized` — gets `202` and no body.
- `GET /mcp` answers `405` with `Allow: POST, DELETE`. There is no
  server-sent event stream, and a stream that never sends anything is worse
  than an honest `405`.
- `DELETE /mcp` answers `204`. Sessions are not tracked, so there is nothing to
  tear down.

Methods: `initialize`, `ping`, `tools/list`, `tools/call`, and the
`notifications/*` messages a client sends unprompted — of which
`notifications/initialized` is ignored and `notifications/cancelled` is acted
on (see below). Anything else is `-32601`.

Errors follow JSON-RPC: `-32700` for unparseable JSON (with HTTP `400`),
`-32600` for a malformed message, `-32601` for an unknown method, `-32602` for
an unknown tool or bad arguments. A tool that *ran* and failed is not a
JSON-RPC error — it comes back as `{"isError": true}` with the reason in the
content, which is how a client tells "your request was wrong" from "the command
exited 1".

## Protocol version negotiation

`initialize` carries the revision the client would like to speak. The server
answers with that revision when it knows it, and with the newest revision it
knows otherwise:

| Client proposes | Server answers |
|---|---|
| `2024-11-05` | `2024-11-05` |
| `2025-03-26` | `2025-03-26` |
| `2025-06-18` | `2025-06-18` |
| anything else, or nothing | `2025-06-18` |

An unknown version is **not** an error. A client from a different year has made
a request the server understands; whether the two can work together is the
client's decision, and the specification expects it to disconnect if it cannot.
The supported set is `folderhost.mcp_http.SUPPORTED_PROTOCOL_VERSIONS` and the
newest entry is `LATEST_PROTOCOL_VERSION`, so a new revision is one line in one
place.

The transport itself does not change between these revisions — this server
speaks the POST-per-request shape that all three describe — so the answer is
about honesty, not about a different code path.

## Filtering `tools/list` by capability

`tools/list` accepts an optional `capabilities` argument: the capability names
the caller actually holds. With it, only tools whose route needs one of those
capabilities are returned.

```json
{"jsonrpc": "2.0", "id": 2, "method": "tools/list",
 "params": {"capabilities": ["read"]}}
```

The mapping is not a second table: each tool's route is looked up in
`folderhost/mcp_tools.ROUTES`, and that route's requirement comes from
`folderhost/auth.ROUTE_CAPABILITY` — the same dict the REST routes are checked
against. A tool whose route nobody has classified is **omitted** rather than
guessed at, because a tool listed under the wrong capability is worse than a
tool a client cannot see.

The four names in the brief are the coarse ones, and `admin` is the umbrella
for everything a `developer` may not do:

| Asked for | Tools whose route needs |
|---|---|
| `read` | `read` |
| `write` | `write` |
| `exec` | `exec` |
| `admin` | `process`, `delete` or `approve` |
| `process`, `delete`, `approve` | exactly that one |

So `["read"]` lists `read_file`, `list_files`, `search_files`, `stat_path`,
`list_history`, `server_info` and the other read-only tools, and nothing else;
`["admin"]` lists `spawn_process`, `kill_process`, `restore_path`, `read_audit`
and `revoke_token`. A capability name nobody recognises filters everything out —
the empty list is the safe answer.

**Calling** a tool that was filtered out is `-32602 unknown tool`, the same
answer as a name that never existed. A filter that only hid a tool from the
list, while still running it on request, would be a suggestion rather than a
boundary.

With no `capabilities` argument, every tool is listed — which is what a client
holding an already-authorised token expects, and what every existing client
gets. The server-side wiring passes the caller's effective capabilities for the
workspace, so the list matches what the routes will actually allow.

## Cancelling a tool call

A tool call can take as long as the command it runs. A client that gives up
should not have to wait for it, and the server should not keep waiting either.

Two ways to say it:

1. **The disconnect itself.** The `/mcp` handler passes
   `is_cancelled=request.is_disconnected`, so a client that closes the
   connection ends the wait. The proxied HTTP call gets a bounded timeout; the
   abandoned thread dies on its own socket timeout.
2. **`notifications/cancelled`.** A JSON-RPC notification carrying the id of the
   request being abandoned:

   ```json
   {"jsonrpc": "2.0", "method": "notifications/cancelled",
    "params": {"requestId": 42}}
   ```

   The id is remembered for `FOLDERHOST_MCP_CANCEL_TTL` seconds (default 300) in
   a small in-memory set, and a `tools/call` carrying that id stops waiting. The
   set is pruned by time, so a client that cancels and never returns leaves
   nothing behind.

Either way the answer is a tool result, not a JSON-RPC error:

```json
{"isError": true, "content": [{"type": "text", "text": "cancelled"}]}
```

That is the same shape as any other failed call, because a cancellation is "the
call produced no answer", not "your request was malformed". A call that runs
past its timeout is reported the same way, with the timeout named in the text.

Cancellation is **cooperative and one-directional**: it stops this server
waiting, it does not kill a command that has already started on the machine. A
`run_command` cancelled this way keeps running until it finishes or the
executor's own timeout stops it. Use `kill_process` for that.

## Tool calls go through the REST API

A tool call is proxied over loopback to the route it names — `read_file` to
`POST /read`, `run_command` to `POST /exec`, and so on. That is one
implementation of each operation, one capability check, one audit record. The
cost is a local HTTP hop per call, measured in fractions of a millisecond.

The consequence worth knowing: **a tool call appears in the audit log as the
route it called**, under the name of the token that made it. There is no
separate "MCP" audit trail to correlate.

## OAuth

There are two grants. Use the first unless a client refuses it.

### Client credentials — the default

```bash
# .env
FOLDERHOST_OAUTH_CLIENTS=cursor-agent:s3cret-value:developer
FOLDERHOST_OAUTH_TTL=3600
```

```bash
curl -sS https://your-tunnel.trycloudflare.com/oauth/token \
  -d grant_type=client_credentials \
  -d client_id=cursor-agent -d client_secret=s3cret-value
```

```json
{"access_token":"fh_…","token_type":"Bearer","expires_in":3600,"scope":"developer"}
```

### Authorization code + PKCE — for clients that will not send a secret

Some MCP clients treat a bearer token as something a *human* authorises, and
implement RFC 6749 §4.1 with RFC 7636 PKCE and nothing else. For those:

```bash
# .env
FOLDERHOST_OAUTH_CLIENTS=cursor-agent:s3cret-value:developer
FOLDERHOST_OAUTH_REDIRECT_URIS=cursor-agent=https://client.example/callback
FOLDERHOST_OAUTH_CODE_TTL=60
```

1. The client sends the browser to `GET /oauth/authorize` with
   `response_type=code`, `client_id`, `redirect_uri`, `state`,
   `code_challenge` and `code_challenge_method=S256`.
2. A **pending approval** appears in the approvals widget at `/ui` — the same
   queue `/spawn` and `/delete` use. Allow it and the browser is redirected to
   `redirect_uri?code=…&state=…`; deny it and it is redirected with
   `error=access_denied`.
3. The client posts the code back to `POST /oauth/token` with
   `grant_type=authorization_code`, `code`, `code_verifier`, `redirect_uri` and
   `client_id`, and gets the same token response client credentials would have
   given it.

What is checked, in order:

- `response_type` must be `code` — anything else is `unsupported_response_type`.
- `client_id` must be one written into `FOLDERHOST_OAUTH_CLIENTS`, and
  `redirect_uri` must be one registered for it (exact match — a prefix match is
  how open redirects happen). Otherwise `invalid_request`.
- `state` must be present. RFC 6749 merely recommends it; we require it, since
  a client that cannot tell its own callback from a cross-site one has no
  business receiving a code.
- `code_challenge_method` must be `S256`, and `code_challenge` must be present.
  `plain` is refused by name: it protects nothing against the attacker PKCE
  exists to stop.
- The code is single use and lives `FOLDERHOST_OAUTH_CODE_TTL` seconds (60).
  It is bound to the challenge, the `redirect_uri` and the `client_id`, and it
  is stored by its SHA-256, so a memory dump is not a code dump.
- At exchange, `BASE64URL(SHA256(code_verifier))` must equal the challenge, and
  the `redirect_uri` and `client_id` must be the ones the code was issued for.
  Any mismatch is `invalid_grant`, and a failed attempt **burns the code** — a
  verifier that does not match is indistinguishable from someone guessing at a
  stolen code, so there is no second try.

| Error code | Means |
|---|---|
| `unsupported_response_type` | `response_type` was not `code` |
| `invalid_request` | a missing or unusable parameter: unknown client, unregistered redirect, absent `state`, absent or non-S256 challenge, absent `code` or `code_verifier` |
| `invalid_grant` | the code is unknown, expired or already used; the redirect URI or client does not match; the verifier does not hash to the challenge |
| `access_denied` | the human said no, or no approval channel is configured (`503`) |

The specific cause is always in `error_description`. No code, verifier,
challenge or secret is ever written to a log or into an error message.

`GET /.well-known/oauth-authorization-server` advertises the authorisation
endpoint, the `code` response type and `code_challenge_methods_supported:
["S256"]` when this flow is switched on, and stays client-credentials-only when
it is not. Advertising an endpoint that is switched off is worse than
advertising nothing.

What this is **not**: a general authorisation server. No dynamic client
registration — a client is a line in `.env` either way, and the click only
proves a human is present, it cannot invent a registration. No refresh token.
No consent screen of its own; the approvals widget is the consent screen. No
revocation endpoint beyond `POST /revoke` for `.env` tokens.

Issued tokens live in memory: a restart forgets them, and the client simply
asks again.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERHOST_MCP` | `1` | serve `POST /mcp`; `0` answers `404` |
| `FOLDERHOST_OAUTH_CLIENTS` | unset | `id:secret[:role]`, comma separated; unset means `/oauth/token` is `404` |
| `FOLDERHOST_OAUTH_TTL` | `3600` | seconds an issued token lives |
| `FOLDERHOST_PUBLIC_URL` | unset | the issuer advertised in the metadata; defaults to the request's own base URL |
| `FOLDERHOST_OAUTH_REDIRECT_URIS` | unset | allowed redirect URIs: `https://…` for any client, or `client_id=https://…\|https://…`; unset means `/oauth/authorize` is `404` |
| `FOLDERHOST_OAUTH_CODE_TTL` | `60` | seconds an authorisation code lives |
| `FOLDERHOST_MCP_CALL_TIMEOUT` | `120` | seconds a single `tools/call` may wait before it is abandoned |
| `FOLDERHOST_MCP_CANCEL_TTL` | `300` | seconds a cancelled request id is remembered |

## Wiring, for whoever owns the routes

`folderhost/mcp_http.py`, `folderhost/oauth.py` and `folderhost/mcp_auth.py`
hold all of the logic; the routes are three calls.

```python
# module level, next to `issuer`
async def ask_a_human(summary: str) -> bool:
    """Route a consent request through the existing approvals queue."""
    try:
        await queue.gate("oauth", summary, "127.0.0.1")  # needs "oauth" in
        return True                                     # FOLDERHOST_APPROVE_ROUTES
    except approvals.Denied:
        return False

auth_server = mcp_auth.AuthorizationServer(
    issuer,
    request_approval=ask_a_human,
    redirect_uris=config.oauth_redirect_uris,   # FOLDERHOST_OAUTH_REDIRECT_URIS
    enabled=bool(config.oauth_clients and config.oauth_redirect_uris),
    code_ttl_s=config.oauth_code_ttl,           # FOLDERHOST_OAUTH_CODE_TTL
)
```

`queue.gate` only waits for a click on a route listed in
`FOLDERHOST_APPROVE_ROUTES`, so add `oauth` there:
`FOLDERHOST_APPROVE_ROUTES=spawn,delete,tool,oauth`. Without it the gate returns
immediately and every authorisation request is approved without a human — which
is the one behaviour this flow must not have.

```python
# GET /oauth/authorize
@app.get("/oauth/authorize")
async def oauth_authorize(request: Request):
    if not auth_server.enabled:
        raise HTTPException(404, "authorization code flow is off "
                                 "(FOLDERHOST_OAUTH_REDIRECT_URIS)")
    try:
        return RedirectResponse(await auth_server.authorize(request.query_params),
                                status_code=302)
    except mcp_auth.AuthorizationError as exc:
        where = auth_server.error_redirect(request.query_params, exc)
        if where:
            return RedirectResponse(where, status_code=302)
        return JSONResponse(exc.as_dict(), status_code=exc.status_code)

# POST /oauth/token — one extra branch before the client-credentials path
if fields.get("grant_type") == "authorization_code":
    try:
        issued = auth_server.exchange(str(fields.get("code") or ""),
                                      str(fields.get("code_verifier") or ""),
                                      str(fields.get("redirect_uri") or ""),
                                      str(fields.get("client_id") or ""))
    except mcp_auth.AuthorizationError as exc:
        return JSONResponse(exc.as_dict(), status_code=exc.status_code,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(issued, headers={"Cache-Control": "no-store"})

# POST /mcp — cancellation and filtering
result = await mcp.ahandle(body, token,
                           is_cancelled=request.is_disconnected,
                           capabilities=spaces.effective_capabilities(
                               request.state.identity.role,
                               request.state.workspace))
```

`issuer.metadata(base, authorization_code=auth_server.enabled)` is what the
metadata route should return.

`McpHttp.handle(body, token)` — the synchronous entry point — is unchanged for
callers that do not pass the new keyword arguments.

## What is not implemented

Said plainly, so nobody plans around it:

- **No SSE stream**, therefore no server-initiated messages, no progress
  notifications and no resumability after a dropped connection.
- **No sessions.** Every POST stands alone; `Mcp-Session-Id` is ignored.
- **No resources or prompts** — tools only, which is what folderhost has.
- **No dynamic client registration**, so a client that insists on it cannot
  connect without a hand-written `.env` entry.
- **No refresh tokens, no token revocation endpoint** for OAuth-issued tokens.
- **No sampling or elicitation** — the server never asks the client for
  anything mid-call.
- **Cancellation does not kill a running command**; it stops the server
  waiting for it.
