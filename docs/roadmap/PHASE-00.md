# Phase 0 — Baseline audit

**Target:** Read-only  
**Status:** Planned  
**Prerequisite:** Owner authorization for read-only audit.

## Objective
Baseline audit for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Inventory routes, dependencies, CLI, transports and deployment files; record commit and CI status.
- [ ] Run existing tests on Windows and Linux; record failures and skips.
- [ ] Audit path traversal, symlink races, auth, approvals, process isolation, resource limits and secret leakage.
- [ ] Produce evidence-ranked findings with reproduction, file/line references and remediation plan.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Audit findings and approved implementation proposal; no implementation.

## Acceptance criteria
No source changes; baseline and findings reviewed by owner.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Stop after reporting; wait for approval before edits.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
