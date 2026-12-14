# FolderHost — Master roadmap

Proposed evolution from single-folder REST host to optional multi-device remote development platform. Versions are proposed, not verified releases.

## Phases

- [ ] [Phase 0: Baseline audit](PHASE-00.md) — Read-only
- [x] [Phase 1: Security hardening](PHASE-01.md) — shipped as **1.8.0 + 1.9.0**
- [x] [Phase 2: Universal AI integration](PHASE-02.md) — shipped as **1.10.0**
- [x] [Phase 3: Workspace and target management](PHASE-03.md) — shipped as **1.11.0**
- [x] [Phase 4: FolderHost Studio](PHASE-04.md) — shipped as **1.12.0**
- [x] [Phase 5: FolderHost Hub](PHASE-05.md) — shipped as **1.13.0**
- [x] [Phase 6: Developer and VPS tools](PHASE-06.md) — shipped as **1.14.0**
- [x] [Phase 7: Multi-agent collaboration](PHASE-07.md) — shipped as **1.15.0**
- [x] [Phase 8: Reliability and performance](PHASE-08.md) — shipped as **1.16.0**
- [x] [Phase 10](PHASE-10.md)
- [x] [Phase 11](PHASE-11.md)
- [x] [Phase 12](PHASE-12.md)
- [x] [Phase 13](PHASE-13.md)
- [x] [Phase 14](PHASE-14.md)
- [x] [Phase 15](PHASE-15.md)
- [x] [Phase 9: Production platform](PHASE-09.md) — shipped as **1.17.0**

## Version numbering

The pack proposed Phase 1 as 1.7.0. The repository had already shipped 1.7.0
(undo) and 1.8.0 (capability roles) by the time Phase 1 was executed, so Phase 1
landed across **1.8.0 and 1.9.0** and the repository's numbering is what the
`CHANGELOG.md` follows. Phase 2 shipped as **1.10.0**: MCP over Streamable HTTP, client-credentials
OAuth and the metadata endpoint. Phases 3 onwards are not yet assigned a
version.

Phase 1 status, from `docs/AUDIT-1.8.0.md` §6: token expiry and revocation,
protected scratch directory, audit redaction, `/exec` cancellation and a
three-platform CI matrix are **done**. Windows process isolation is **not** —
it needs a decision about how folderhost is installed, not a patch.

## Global gates
Preserve v1 and standalone mode; deny unauthorized access; separate human approval from agent identity; verify Windows/Linux compatibility; do not merge unverified changes. Start with Phase 0 only.
