# Phase 7 — Multi-agent collaboration

**Target:** 2.3.0  
**Status:** Planned  
**Prerequisite:** Phase 6 accepted; baseline recorded.

## Objective
Multi-agent collaboration for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Implement durable jobs, agent identities, leases and workspace ownership.
- [ ] Add optimistic file versions, atomic patching and conflict detection.
- [ ] Support dependency-aware parallel tasks, cancellation, idempotency and bounded concurrency.
- [ ] Expose Foreman-compatible execution interface and per-agent audit trail.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Concurrent edits cannot silently overwrite; dependency ordering, cancellation and restart recovery tested.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
