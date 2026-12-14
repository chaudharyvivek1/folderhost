# The hub

Each computer runs its own folderhost behind its own tunnel. The hub makes them
one address.

```
your agent ──> hub (one URL, one token)
                 ├── vivek-pc    online   v1.13.0
                 ├── vps         online   v1.13.0
                 └── laptop      offline
```

Without a hub you keep a URL and a token per machine and pick one before every
request. With a hub you keep one of each, and name the machine in the request.

## Running it

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # the hub token
```

```bash
# .env
FOLDERHOST_HUB_TOKEN=<that>
FOLDERHOST_HUB_PORT=8788
FOLDERHOST_HUB_DEVICES=.folderhost/hub-devices.json
```

```bash
python -m folderhost.hub
```

Open `http://127.0.0.1:8788/hub` for the dashboard — add devices, see which are
up, and send a test request to one. Put it behind its own tunnel if you want it
from elsewhere; it is a normal HTTP service.

## Registering a device

```bash
curl -sS $HUB/devices -H "Authorization: Bearer $HUB_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id":"vivek-pc","url":"https://pc.trycloudflare.com","token":"<that device token>","label":"Vivek PC"}'
```

`id` is what you will address it by. The URL is the device's tunnel, the token
is the device's own token — the hub does not mint them, it stores them.

Registering the same id again updates it, so re-pairing after a tunnel restart is
one call. That is the whole reason the hub exists: **quick tunnel URLs change on
restart**, and this is where you fix the new one.

## Sending a request

```bash
curl -sS $HUB/route -H "Authorization: Bearer $HUB_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"device":"vivek-pc","route":"/read","body":{"path":"README.md"}}'
```

```json
{"device":"vivek-pc","route":"/read","status":200,"duration_ms":42,
 "body":{"path":"README.md","content":"# …","mtime_ns":1765000000123456789}}
```

The device's own answer comes back unchanged, with the status it chose — a `403`
from a role ceiling stays a `403`, not a hub error. The hub adds only three
things: which device, which route, and how long it took.

Every device route works, including `/exec`, `/spawn`, `/mcp` and `/workspaces`.
The device's own roles, approvals, locks and audit log all still apply: the hub
holds a token, not a privilege.

## Endpoints

| Route | Body | Returns |
|---|---|---|
| `POST /devices` | `{id, url, token, label}` | the device, never its token |
| `POST /devices/list` | `{}` | every device, probed for health |
| `POST /devices/remove` | `{id}` | `{removed: bool}` |
| `POST /route` | `{device, route, body}` | the device's own response |
| `GET /healthz` | — | no token needed |
| `GET /hub` | — | the dashboard, no token needed |

All but the last two need `Authorization: Bearer <hub token>`.

Health is probed at most every five seconds, in parallel, with a three-second
timeout per device — a dead device is reported as offline rather than making the
list wait for it.

## What the hub is, and is not

**It is** a registry and a forwarder: a list of devices, their health, and a way
to address one by name.

**It is not** a queue, a scheduler, or a place to run anything. Nothing is
stored except the device list, and nothing happens unless a request arrives.

Deliberate limits, all of them honest:

- **The registry is a JSON file, not a database.** A list of devices does not
  justify SQLite, let alone Postgres.
- **Devices are dialled, not dialling.** The hub calls each device's tunnel.
  That needs no inbound port beyond the tunnel the device already has, and no
  long-lived connection to supervise. The cost: a device that is down fails at
  request time instead of vanishing from a live socket.
- **No pairing ceremony.** Adding a device is one authenticated POST. There is
  no QR code, no out-of-band confirmation, no per-device approval — the admin
  token is the trust anchor, and if it leaks, every device it knows about leaks
  with it. That is why the admin and agent credentials are separate.

## Who may do what

Two credentials, on purpose. Before 1.18.0 one token both administered the fleet
and forwarded requests, which meant an agent that only needed to send a request
could register a device pointing anywhere.

```bash
FOLDERHOST_HUB_TOKEN=<admin>          # register, remove, and everything else
FOLDERHOST_HUB_AGENT_TOKEN=<agent>    # forward requests; no fleet changes
# or, for more than two:
FOLDERHOST_HUB_TOKENS=alice:<tok>:operator,carol:<tok>:observer
```

| Role | May |
|---|---|
| `admin` | everything, including changing the device list |
| `operator` | every kind of request; no device-list changes |
| `agent` | forward requests and read; no fleet listing, no credential routes |
| `observer` | look, do not touch |

`POST /identity` says what the token you hold can do, which is what a 403 should
point you at. The route→capability map is closed: a device route that is not in
it cannot be forwarded at all.

## Where the hub may connect

Every outbound request — probe, health check, version check, forward — goes
through one policy:

| Setting | Default | Meaning |
|---|---|---|
| https only | on | `http://` refused unless the host is loopback or you set `FOLDERHOST_HUB_ALLOW_PLAINTEXT=1` |
| `FOLDERHOST_HUB_ALLOW_PRIVATE` | off | allow 10/8, 172.16/12, 192.168/16, link-local |
| `FOLDERHOST_HUB_ALLOW_LOOPBACK` | off | allow 127/8 and ::1 |
| `FOLDERHOST_HUB_ALLOWED_HOSTS` | unset | an explicit allowlist, checked before DNS |
| `FOLDERHOST_HUB_ALLOWED_PORTS` | 80, 443, 8080, 8443, 8787, 8788 | ports a device may live on |
| `FOLDERHOST_HUB_TIMEOUT` | 20 | seconds; keep it above the device's `/exec` allowance |
| `FOLDERHOST_HUB_MAX_RESPONSE` | 10485760 | bytes read from one response |

Cloud metadata addresses (`169.254.169.254`, `100.100.100.200`, `fd00:ec2::254`)
are refused by name and by resolved address. Redirects are not followed. The
peer address is re-checked after connecting, so a name that changes between
validation and connection is caught before a request is sent.

A device that no longer satisfies the policy is kept in the registry marked
`valid: false` with the reason, rather than deleted — the operator needs to see
what changed.

## Security

The hub is a **credential vault**: it stores a working token for every device.
That makes its own token the most valuable secret in the system.

- The registry file is written `0600`, and the token goes in after the mode is
  set, not before.
- A device token never appears in any response, including `/devices/list`.
- The hub refuses to start without a token rather than running open.
- Removing a device deletes its token from the file — that is the revocation
  story on the hub side. On the device side, `POST /revoke` kills the token the
  hub was using, which is the belt to that braces.

If the hub is exposed to the internet, put Cloudflare Access in front of it.
Everything it knows is behind one bearer token.
