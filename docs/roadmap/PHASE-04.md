# Phase 4 — FolderHost Studio

**Target:** 2.0.0  
**Status:** Planned  
**Prerequisite:** Phase 3 accepted; baseline recorded.

## Objective
FolderHost Studio for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Build Next.js dashboard with file explorer, Monaco editor, upload/download and history.
- [ ] Add xterm.js terminal with authenticated WebSocket, PTY/ConPTY, resize, cancellation and session expiry.
- [ ] Add device/workspace selector, process logs, approval center and audit views.
- [ ] Protect browser sessions, origins, CSRF and WebSocket authorization; avoid storing tokens in localStorage.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Playwright workflows pass; unauthorized terminal and file operations denied; manual operation works without AI.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
