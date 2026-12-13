# Permissions

`/exec` and the read routes answer to the token alone. The routes that can
destroy something, or start something that outlives the request, can be made to
wait for a human click first. This page is the whole rule set.

## The decision, in order

A guarded route is decided by the first rule that matches:

| # | Condition | Outcome |
|---|---|---|
| 1 | `FOLDERHOST_APPROVALS=0`, or the route is not in `FOLDERHOST_APPROVE_ROUTES` | runs |
| 2 | the command matches `FOLDERHOST_DENY_CMDS` | refused, `403`, never offered |
| 3 | the command matches `FOLDERHOST_APPROVE_CMDS` | runs, recorded as auto-approved |
| 4 | otherwise | a pending request appears in the widget and the caller waits |

Rule 4 ends in one of three ways: **Allow** runs it, **Deny** refuses it with
`403`, and if nobody answers within `FOLDERHOST_APPROVAL_TIMEOUT` the
`FOLDERHOST_APPROVAL_DEFAULT` decides - `deny` unless you set `allow`.

A refused request returns `403` with a `detail` that names the rule that refused
it, so an agent can tell "a human said no" from "it timed out".

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERHOST_APPROVALS` | `0` | master switch; off by default so an upgrade never blocks existing scripts |
| `FOLDERHOST_APPROVE_ROUTES` | `spawn,delete` | any of `spawn`, `delete`, `write`, `move`, `mkdir`, `exec` |
| `FOLDERHOST_APPROVAL_TIMEOUT` | `120` | seconds the caller waits |
| `FOLDERHOST_APPROVAL_DEFAULT` | `deny` | `deny` or `allow` when nobody clicks |
| `FOLDERHOST_APPROVE_CMDS` | unset | comma-separated regexes that skip the wait |
| `FOLDERHOST_DENY_CMDS` | unset | comma-separated regexes refused outright |
| `FOLDERHOST_APPROVAL_IPS` | unset | addresses that may click; empty means any token holder |
| `FOLDERHOST_UI` | `1` | serve the widget at `/ui`; `0` hides it |

Patterns are Python regular expressions, matched case-insensitively anywhere in
the command line. A pattern that does not compile is ignored rather than
treated as a match, so a typo can never widen access.

Commands are comma separated, which means a pattern cannot contain a comma.
Use a character class (`{1,3}` becomes `{1;3}`) or a pattern that avoids it.

## The widget

`GET /ui` serves one HTML file. It needs no token to load, because a browser
cannot send an `Authorization` header for a page; the page asks for the token
once and keeps it in `localStorage`. It then polls `/approvals` every two
seconds while open, and every eight seconds while closed, so the badge count
stays honest.

Three tabs:

- **Approvals** - route, summary, requesting IP, age, and a countdown to the
  timeout. Allow and Deny.
- **Processes** - everything `/spawn` started, running or finished, with Stop.
- **Rules** - the table above, read-only, as the server currently has it.

Anyone holding the token can read the widget's data. Only an address in
`FOLDERHOST_APPROVAL_IPS` may press Allow or Deny, and an empty list means any
token holder may - which is the honest description of a single-user tool.

## Worked example

Start a dev server while approvals are on:

```bash
curl -sS $URL/spawn -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"cmd":"npm run dev","cwd":"web"}'
```

The call does not return. In the widget a row appears - `/spawn`,
`npm run dev (cwd web)`, your IP, counting down from 120. Click Allow and the
curl returns the usual `{"id": ..., "pid": ..., "running": true}`. Click Deny,
or wait two minutes, and it returns:

```json
{"detail": "spawn refused: nobody approved it within 120s (FOLDERHOST_APPROVAL_TIMEOUT)"}
```

## Why it is off by default

An upgrade that silently starts blocking `/delete` for 120 seconds would break
every script and agent already using the folder. Turning it on is one line in
`.env`, and the launcher writes that line - set to `1` - into a fresh install.

## Several agents

`FOLDERHOST_TOKENS=alice:<tok>,bob:<tok>` gives each agent its own identity.
Every audit record then carries `agent`, and the widget shows it. A token that
is not in the list is rejected exactly like a wrong password.

`FOLDERHOST_LOCKS=1` (the default) enables advisory locks:

| Route | Body | Does |
|---|---|---|
| `POST /lock` | `{"path","ttl_s","note"}` | take a lease; `423` if another agent holds it |
| `POST /unlock` | `{"path"}` | release your own; `released: false` if it is not yours |
| `POST /locks` | `{}` | list holders, notes and remaining seconds |

A lock on a folder covers every path under it. `/write`, `/delete` and `/move`
return `423 Locked` while somebody else holds a covering lock. Locks expire, so
an agent that dies mid-task does not wedge the folder - the worst case is
waiting out the lease.

`POST /write` also takes `if_mtime`: the mtime you last saw. A mismatch is `409`
with the current value, and nothing is written. That is the difference between a
lost update and an error the agent can retry.
