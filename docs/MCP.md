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
`notifications/*` messages a client sends unprompted. Anything else is
`-32601`.

Errors follow JSON-RPC: `-32700` for unparseable JSON (with HTTP `400`),
`-32600` for a malformed message, `-32601` for an unknown method, `-32602` for
an unknown tool or bad arguments. A tool that *ran* and failed is not a
JSON-RPC error — it comes back as `{"isError": true}` with the reason in the
content, which is how a client tells "your request was wrong" from "the command
exited 1".

## Tool calls go through the REST API

A tool call is proxied over loopback to the route it names — `read_file` to
`POST /read`, `run_command` to `POST /exec`, and so on. That is one
implementation of each operation, one capability check, one audit record. The
cost is a local HTTP hop per call, measured in fractions of a millisecond.

The consequence worth knowing: **a tool call appears in the audit log as the
route it called**, under the name of the token that made it. There is no
separate "MCP" audit trail to correlate.

## OAuth

Clients that expect to obtain a token rather than be handed one can use a
client-credentials grant:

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

`GET /.well-known/oauth-authorization-server` advertises the token endpoint, so
a client that looks first will find it.

What this is **not**: an authorisation server. No interactive login, no consent
screen, no dynamic client registration, no refresh token, no revocation
endpoint beyond `POST /revoke` for `.env` tokens. A client id and secret are
written into `.env` by the operator, and that is the whole registration story.
If you need more than that, put Cloudflare Access in front and let it do the
identity work.

Issued tokens live in memory: a restart forgets them, and the client simply
asks again.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERHOST_MCP` | `1` | serve `POST /mcp`; `0` answers `404` |
| `FOLDERHOST_OAUTH_CLIENTS` | unset | `id:secret[:role]`, comma separated; unset means `/oauth/token` is `404` |
| `FOLDERHOST_OAUTH_TTL` | `3600` | seconds an issued token lives |
| `FOLDERHOST_PUBLIC_URL` | unset | the issuer advertised in the metadata; defaults to the request's own base URL |

## What is not implemented

Said plainly, so nobody plans around it:

- **No SSE stream**, therefore no server-initiated messages, no progress
  notifications and no resumability after a dropped connection.
- **No sessions.** Every POST stands alone; `Mcp-Session-Id` is ignored.
- **No resources or prompts** — tools only, which is what folderhost has.
- **No dynamic client registration**, so a client that insists on it cannot
  connect without a hand-written `.env` entry.
