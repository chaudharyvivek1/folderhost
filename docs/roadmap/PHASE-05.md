# Phase 5 — FolderHost Hub

**Target:** 2.1.0  
**Status:** Planned  
**Prerequisite:** Phase 4 accepted; baseline recorded.

## Objective
FolderHost Hub for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Build optional central gateway and outbound device agent connections.
- [ ] Implement explicit device-owner pairing, unique device credentials, heartbeat and revocation.
- [ ] Route requests to authorized device/workspace; use correlation IDs, deadlines and bounded queues.
- [ ] Support reconnect, offline status and direct standalone mode; document trust boundaries.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Three-device test including offline/reconnect and revoked device; cross-device authorization tests pass.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
