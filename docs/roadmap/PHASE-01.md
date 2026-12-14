# Phase 1 — Security hardening

**Target:** 1.7.0  
**Status:** Planned  
**Prerequisite:** Phase 0 accepted; baseline recorded.

## Objective
Security hardening for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Implement scoped, expiring, revocable tokens and workspace authorization.
- [ ] Separate operator approval credentials from agent credentials; bind approvals to exact operation and expiry.
- [ ] Apply isolation to exec and spawn; fail closed when required isolation is unavailable; use unprivileged service accounts.
- [ ] Protect internal metadata and secrets; audit redaction, rate limits, atomic file operations and process cleanup.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
Negative authorization tests, traversal and race tests, sandbox canary tests and approval replay tests pass.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
