# FolderHost Studio

`GET /studio` is the dashboard: the half of folderhost you use without an AI.

```
https://your-tunnel.trycloudflare.com/studio
```

Open it, paste the token from `.folderhost/ai-prompt.md`, and the page keeps it
in `localStorage` under `folderhost.token`. It is never put in a URL. Any `401`
clears it and returns you to the card with a red line saying the token was
rejected.

The page is one file — no CDN, no font, no build step, no framework — because it
has to work on a machine whose only network path is the tunnel.

## The four regions

**Header.** The current workspace as a chip, with its role beside it; the server
version; a live dot (mint = connected, amber = *n* approvals waiting, red =
offline); and one line of metrics — free disk, uptime, CPU count, sandbox.

**Left rail (260px).** The workspace picker, then five tabs.

| Tab | What it shows |
|---|---|
| Files | A tree from `/list`, one level at a time. Directories expand, files open in the editor. Sizes beside each name. |
| Processes | Running first, with a Stop button; click a row for its log, polled every 2s while open. Below it, an **in flight** section from `/running`: the `/exec` calls currently holding a concurrency slot. |
| Approvals | Each pending request with route, summary, agent, IP and a countdown that ticks. Allow and Deny. |
| Trash | What `/delete` removed — path, agent, size, age — with Restore. |
| Audit | The last 200 records from `/audit`, newest first, filterable by action, path, command, agent, role or IP. Says so plainly when the log is switched off. |

**Centre — the editor.** Line numbers in a gutter that scrolls with the text, a
dirty dot, and Save on `Ctrl/Cmd+S`.

Saving sends the `if_mtime_ns` from the read that opened the file. If the file
changed underneath you, the server answers `409` and the page shows a banner —
*changed on disk since you opened it* — with **Reload** and **Overwrite anyway**.
Focusing the window also re-checks with `/stat`, so the conflict is visible
before you type rather than after you lose work.

A file the server returns as base64, or one too large to read whole, shows
"binary or too large — not editable" with the reason and the size, rather than
a page of garbage.

**Bottom — the command runner.** A one-line command, a `cwd`, a timeout, and
output with stdout and stderr in different colours, plus the exit code, the
duration and badges for `timed out`, `truncated` and `cancelled`. Up/Down walks
your history; **Background** sends the command to `/spawn` instead.

It is **not an interactive shell** — there is no PTY, stdin is empty, and the
output arrives when the command finishes. The placeholder says so, because a
terminal that silently swallows `sudo` prompts is worse than one that admits
what it is.

## Workspaces

The picker at the top of the rail sends `X-Folderhost-Workspace` on every
request. Switching reloads the tree, the metrics and the open tab — and
deliberately **leaves the editor buffer alone**, so unsaved edits are never
dropped by a click. Opening another file asks first.

## What it does not do

- No syntax highlighting, no autocomplete, no LSP. It is a textarea with line
  numbers, chosen so the page stays one file with no build step.
- No interactive terminal (see above), no file upload, no drag-and-drop.
- No token beyond the one in `localStorage`; there is no per-workspace token in
  the browser.
- No polling of the audit log — it fetches when you open the tab.

## Relationship to the widget

`/ui` is the small floating approval widget: one circle, three tabs, made to sit
on top of a page you are already looking at. `/studio` is the full dashboard.
Both read the same API with the same token; neither needs the other.
