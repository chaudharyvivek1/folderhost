# Phase 14 — Reliability gaps

**Target:** 1.21.0. **Closes:** AUD-04, AUD-05, and the Phase 8 partials.

## Scope

- **Job ownership.** A job can be scoped to an identity; only that identity may
  claim or complete it. Default stays open, so nothing breaks.
- **`/spawn` per workspace.** The process's log and cwd follow the workspace it
  was started in.
- **Resumable upload endpoint.** `begin` / `chunk` / `finish` with an offset
  check, so two agents cannot interleave an append.
- **Per-workspace size quota**, measured on demand rather than on every write.
- **Load and failure testing.** A scripted run: 50 concurrent `/exec`, a device
  killed mid-request, a disk filled to the floor, a restart with jobs in flight.
  Results recorded, not asserted.

## Exit criteria

- [ ] Every failure mode has a test that provokes it
- [ ] The load report is in `docs/` with numbers and hardware
- [ ] No partial from Phase 8 remains without a stated reason
