# FolderHost implementation pack

**Phase 0 has been performed.** The evidence report is at
[`../AUDIT-1.8.0.md`](../AUDIT-1.8.0.md), against commit `1929613` (1.8.0).
It records fourteen findings, the test baseline and a proposed Phase 1 scope;
implementation waits on the owner's approval.

Start with [ROADMAP.md](ROADMAP.md) and [PHASE-00.md](PHASE-00.md). Each phase is a standalone execution brief. These are proposed plans based on the repository README and prior discussion, not an audited implementation. No repository changes have been made.

Target architecture: standalone agents on Windows/Linux/macOS, optional Hub, REST v1/v2, MCP stdio/HTTP, authenticated web UI and terminal. Each device owner explicitly authorizes workspace roots. Never assume arbitrary AI chats can call authenticated APIs.
