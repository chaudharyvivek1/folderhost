# Phase 15 — Documentation reconciliation and 2.0.0

**Target:** 2.0.0. **Closes:** the documentation half of Phase 10.

## Scope

- Reconcile `ROADMAP.md`, `SECURITY.md`, `CHANGELOG.md` and every phase report
  against the code, with a script that fails CI when a route, a setting or a
  tool exists in one and not the other.
- Correct every outdated version reference.
- Separate, in one table, what is shipped from what is deferred — the honest
  list is [REQUIREMENTS-COVERAGE.md](../../REQUIREMENTS-COVERAGE.md).
- Cut 2.0.0 for the breaking change Phase 11 and 12 will need: the hub's second
  credential and the MCP negotiation.

## Exit criteria

- [ ] A CI check that documentation and code agree
- [ ] No claim in `README.md` that a test does not back
- [ ] 2.0.0 tagged with a migration note for anyone on 1.x
