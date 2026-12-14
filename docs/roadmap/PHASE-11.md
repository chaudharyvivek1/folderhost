# Phase 11 — Hub hardening

**Status:** implemented on `feature/phase-11`, **awaiting review**. Evidence: [docs/PHASE-11-REPORT.md](../PHASE-11-REPORT.md).

Nine confirmed defects, ordered by blast radius.

## Scope

| Order | ID | Work |
|---|---|---|
| 1 | HUB-04 | Destination validation: refuse loopback, link-local, multicast and metadata addresses; re-check after DNS; allow an explicit opt-in for local devices |
| 2 | HUB-03 | Split the credential: `FOLDERHOST_HUB_TOKEN` administers, `FOLDERHOST_HUB_AGENT_TOKEN` only routes and lists |
| 3 | HUB-01 | Refuse `http://` unless the host resolves to loopback or the operator opts in |
| 4 | HUB-05 | `asyncio.to_thread` at the three call sites; a bounded executor for probes |
| 5 | HUB-10 | `ThreadPoolExecutor(min(16, devices))`, health cached for `HEALTH_TTL` |
| 6 | HUB-06 | Hub timeout above the device maximum, configurable, with a distinct "hub gave up" error |
| 7 | HUB-07 | Cap the upstream read at `FOLDERHOST_HUB_MAX_RESPONSE`, truncate with a marker |
| 8 | HUB-08 | Explicit Windows ACL on the registry file |
| 9 | HUB-09 | Load `.env` through `folderhost/envfile.py` before reading settings |
| 10 | HUB-02 | Regression test only: a redirect must never carry the device token |

## Exit criteria

- [x] A regression test per finding — 34 in `tests/test_hub_security.py`
- [x] `SECURITY.md` §23 documents the hub's trust model and its credentials
- [x] No hub route can be made to contact an address the operator did not choose
- [x] The audit's reproductions no longer reproduce
- [x] CI green on ubuntu, windows and macos (run 49294199563)
