# Phase 6 — Developer and VPS tools

**Target:** 2.2.0  
**Status:** Planned  
**Prerequisite:** Phase 5 accepted; baseline recorded.

## Objective
Developer and VPS tools for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Add typed Git status/diff/pull/commit operations with explicit write permissions.
- [ ] Add scoped PM2, systemd and Docker management; avoid exposing unrestricted privileged sockets.
- [ ] Add application preview ports with authentication and target allowlists.
- [ ] Add build/deploy jobs with logs, approval, health checks and rollback; expose CPU/RAM/disk metrics.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Test on disposable Ubuntu VPS and Windows; failed deployment rolls back; privileged operations denied by default.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
