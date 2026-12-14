# Phase 13 — Platform verification and Windows isolation

**Target:** 1.20.0. **Closes:** AUD-06, AUD-07.

## Scope

- **Run the matrix.** Execute the suite on Windows and macOS for the first time
  since 1.3.0. Every failure is a finding, not a flake.
- **Windows process isolation.** The decision that has been open since Phase 1:
  a dedicated unprivileged account created by the installer, with ACLs on the
  box folder, and folderhost refusing to start elevated without
  `FOLDERHOST_ALLOW_ELEVATED=1`.
- **Deployment profiles.** `dev`, `server`, `locked` — each a documented set of
  settings, checked by `python -m folderhost doctor`.
- **Verified sandboxing.** `bwrap` on Linux and Docker as the alternative, with
  `POST /info` reporting which one is actually in force.

## Exit criteria

- [ ] Green on three platforms, with the run IDs recorded
- [ ] `POST /info` cannot report `sandbox: "none"` on a `locked` profile
- [ ] The installer offers the account and refuses to run elevated by default
- [ ] `SECURITY.md` §2 rewritten from "open" to what is actually true
