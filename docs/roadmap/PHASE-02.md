# Phase 2 — Universal AI integration

**Target:** 1.8.0  
**Status:** Planned  
**Prerequisite:** Phase 1 accepted; baseline recorded.

## Objective
Universal AI integration for FolderHost while preserving standalone operation and existing interfaces.

## Implementation tasks
- [ ] Preserve REST and stdio MCP; add Streamable HTTP MCP endpoint using shared service layer.
- [ ] Implement compatible OAuth discovery and scoped authorization; keep secrets out of URLs and logs.
- [ ] Expose typed tools for list/read/search/patch/exec with explicit workspace and limits.
- [ ] Document stable tunnel setup, OpenAPI Actions integration and client-specific configuration.

## Deliverables
- [ ] Evidence report with commit SHA and affected files.
- [ ] Implementation, regression tests, updated API/configuration documentation and migration notes.

## Acceptance criteria
MCP initialization, tool discovery and authorized calls verified with supported clients; unsupported clients documented; no claims of universal chat compatibility.

## Execution rules
- Do not expose production credentials or use unrestricted root/admin execution.
- Record actual commands, results, skipped tests and residual risks.
- Use an isolated branch; verify rollback and obtain approval before merge.

## Completion report
Record baseline/final SHA, changes, test results, blockers, security impact, compatibility, rollback and next-phase recommendation.
