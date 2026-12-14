# Workspaces

An instance can host more than one folder. Each is a **workspace**: its own
root, its own ceiling, its own name. A request says which one it means with a
header, and a request that says nothing gets the default — so every client that
existed before this feature keeps working unchanged.

## The file

```json
{
  "default": "app",
  "workspaces": [
    {"id": "app",  "root": "D:/vrushatech", "role": "developer", "label": "VrushaTech"},
    {"id": "site", "root": "D:/sites/landing", "role": "developer"},
    {"id": "nginx", "root": "C:/nginx/conf", "role": "viewer", "label": "nginx config"}
  ]
}
```

`FOLDERHOST_WORKSPACES` points at it. Left unset, a `workspaces.json` beside the
project is picked up if one exists; with neither, the instance is what it always
was — one root, `FOLDERHOST_ROOT`, named `default`.

An entry needs `id` and `root`. `role` defaults to `owner`, `label` to the id.
An entry that is missing a field, names a directory that is not there, repeats
an id, or names a role that does not exist is **skipped and reported**, not
silently ignored — `POST /workspaces` lists what was skipped, and a file with
nothing usable stops the server with a sentence instead of a traceback.

## Choosing one

```
X-Folderhost-Workspace: nginx
```

Every route honours it. No header means the default workspace.

```bash
curl -sS $URL/read -H "Authorization: Bearer $TOK" \
  -H "X-Folderhost-Workspace: site" \
  -H "Content-Type: application/json" -d '{"path": "index.html"}'
```

An unknown id is `400` with the real ids in the message, so an agent that
guesses wrong is told what to guess instead.

## The ceiling

A workspace's `role` is a **maximum**, never a grant. The effective role is the
lesser of the token's role and the workspace's:

| Token role | Workspace role | What happens there |
|---|---|---|
| `owner` | `owner` | everything |
| `owner` | `viewer` | reads only — the ceiling wins |
| `developer` | `owner` | developer — the token wins |
| `viewer` | `operator` | viewer |

A refusal names both, so there is nothing to guess:

```json
{"detail": "owner (owner) cannot write in workspace nginx (ceiling: viewer)"}
```

This is the point of the feature as much as multiple roots: the nginx config is
read-only for *everyone*, whatever token arrives.

## What is per workspace, and what is not

| Thing | Scope |
|---|---|
| The path jail | per workspace — `..` cannot climb from one root into another |
| `/read`, `/write`, `/patch`, `/stat`, `/list`, `/search`, `/mkdir`, `/move`, `/delete` | per workspace |
| `/exec` — its working directory | per workspace |
| Trash and file history | per workspace, under `<root>/.folderhost/` |
| Locks | per workspace: a lock on `src` in `app` does not block `src` in `site` |
| Spawned processes and their logs | **default workspace only** — the log lives under its `.folderhost` |
| The audit log | one file, every workspace, each record carrying the workspace id |

The spawn limitation is real and temporary: `/spawn` always runs against the
default workspace until Phase 7 gives processes a workspace of their own.

## The version prefix

Every route is also served under `/api/v2`, same handlers, same capabilities:

```
POST /read          POST /api/v2/read
POST /exec          POST /api/v2/exec
```

Additive on purpose — the old paths are not deprecated, and nothing needs to
change to keep working. The prefix exists so a future breaking change has
somewhere to live. Capability checks normalise the prefix, so `/api/v2/write`
is refused for exactly the same reasons as `/write`.

## Why not one instance per folder?

You can run several instances, one per folder, each with its own token and
tunnel. Workspaces are for when you want one token, one tunnel, one audit log
and one widget, with the folders kept apart — and a per-folder ceiling that a
leaked token cannot exceed.
