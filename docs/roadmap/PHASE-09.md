# Phase 9 — Production platform

**Target:** 3.0.0  
**Status:** Planned  
**Prerequisite:** Phase 8 accepted; baseline recorded.

## Objective
Production platform for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Package signed or verifiable cross-platform installers and safe update/rollback workflow.
- [ ] Add team roles, device lifecycle, SDKs and documented extension interfaces.
- [ ] Complete threat model, deployment guides, operational runbooks and compatibility matrix.
- [ ] Perform independent security review, release candidate testing and migration rehearsal.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
All release gates green; unresolved critical/high security issues block release; owner approves rollout.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
