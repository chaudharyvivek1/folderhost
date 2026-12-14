# Phase 3 — Workspace and target management

**Target:** 1.9.0  
**Status:** Planned  
**Prerequisite:** Phase 2 accepted; baseline recorded.

## Objective
Workspace and target management for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Add persistent device and workspace IDs, explicit root registration and per-workspace policies.
- [ ] Implement v2 file and terminal APIs with device/workspace targets and relative paths.
- [ ] Normalize Windows drive, UNC and Linux paths; reject escapes and unauthorized workspace selection.
- [ ] Migrate single-root configuration while retaining v1 behavior and provide rollback.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Cross-workspace access denied; v1 regression suite passes; migration and rollback tested.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
