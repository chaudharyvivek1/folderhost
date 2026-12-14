# Phase 12 — MCP conformance

**Target:** 1.19.0. **Closes:** AUD-01, AUD-02, AUD-03.

## Scope

- **Protocol negotiation.** Accept the client's proposed `protocolVersion` and
  answer with the closest supported one instead of a fixed `2024-11-05`.
- **Authorization code + PKCE.** A consent screen backed by the approvals
  machinery, so clients that refuse client-credentials can connect.
- **Cancellation propagation.** A client that disconnects cancels the proxied
  call, the way `/exec` already does.
- **Real client verification.** Connect ChatGPT, Claude and Cursor to a live
  instance and record what happened. **No compatibility claim ships without a
  successful connection.**
- **Hub MCP endpoint.** One `/mcp` that exposes `device` and `workspace` as
  first-class arguments, so an agent addresses `vivek-pc:/read` rather than
  being routed per device.

## Exit criteria

- [ ] Three clients connected, with transcripts or screenshots in the report
- [ ] PKCE flow tested end to end, including a refusal
- [ ] A cancelled call leaves no process running on the device
- [ ] `docs/MCP.md` states exactly which clients were verified, and when
