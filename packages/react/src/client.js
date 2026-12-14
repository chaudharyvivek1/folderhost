// The transport. One method per route, one place that knows the two headers.
//
// Written for both runtimes: `fetch` is global in a browser and in Node 18+,
// so this file has no import of its own and can be concatenated into the UMD
// build untouched.

export class FolderhostError extends Error {
  constructor(status, detail, route) {
    super(`${route} -> ${status}: ${detail}`);
    this.name = "FolderhostError";
    this.status = status;
    this.detail = detail;
    this.route = route;
  }
}

export class Client {
  constructor({ url, token, workspace = null, fetchImpl = null }) {
    if (!url) throw new Error("Client needs a url");
    if (!token) throw new Error("Client needs a token");
    this.url = String(url).replace(/\/+$/, "");
    this.token = token;
    this.workspace = workspace;
    this.fetch = fetchImpl || globalThis.fetch;
    if (!this.fetch) throw new Error("no fetch available; pass fetchImpl");
  }

  with(workspace) {
    return new Client({ url: this.url, token: this.token, workspace,
                        fetchImpl: this.fetch });
  }

  async call(route, body = {}, { timeoutMs = 60000, signal = null } = {}) {
    const path = route.startsWith("/") ? route : `/${route}`;
    const headers = { "Content-Type": "application/json",
                      Authorization: `Bearer ${this.token}` };
    if (this.workspace) headers["X-Folderhost-Workspace"] = this.workspace;

    const timer = setTimeout(() => {}, 0);
    clearTimeout(timer);
    const controller = signal ? null : new AbortController();
    const id = controller && setTimeout(() => controller.abort(), timeoutMs);

    try {
      const response = await this.fetch(this.url + path, {
        method: "POST",
        headers,
        body: JSON.stringify(body || {}),
        signal: signal || (controller && controller.signal),
      });
      const raw = await response.text();
      let data = {};
      try { data = raw ? JSON.parse(raw) : {}; } catch { data = { raw }; }
      if (!response.ok) {
        throw new FolderhostError(response.status,
          (data && data.detail) || response.statusText, path);
      }
      return data;
    } finally {
      if (id) clearTimeout(id);
    }
  }

  // ------------------------------------------------------------------ meta
  info() { return this.call("/info"); }
  workspaces() { return this.call("/workspaces"); }
  quota() { return this.call("/quota"); }
  orphans() { return this.call("/orphans"); }

  // ----------------------------------------------------------------- files
  read(path, options = {}) { return this.call("/read", { path, ...options }); }
  write(path, content, options = {}) {
    return this.call("/write", { path, content, ...options });
  }
  patch(path, oldText, newText, options = {}) {
    return this.call("/patch", { path, old: oldText, new: newText, ...options });
  }
  stat(path) { return this.call("/stat", { path }); }
  list(path = ".", depth = 1) { return this.call("/list", { path, depth }); }
  remove(path, recursive = false) {
    return this.call("/delete", { path, recursive });
  }
  mkdir(path) { return this.call("/mkdir", { path }); }

  // --------------------------------------------------------------- running
  exec(cmd, { cwd = ".", timeout = null } = {}) {
    const body = { cmd, cwd };
    if (timeout) body.timeout = timeout;
    return this.call("/exec", body, { timeoutMs: ((timeout || 60) + 30) * 1000 });
  }
  spawn(cmd, { cwd = ".", name = null } = {}) {
    const body = { cmd, cwd };
    if (name) body.name = name;
    return this.call("/spawn", body);
  }
  processes() { return this.call("/processes"); }
  logs(id, tail = true) { return this.call("/logs", { id, tail }); }
  kill(id) { return this.call("/kill", { id }); }
  running() { return this.call("/running"); }

  // ------------------------------------------------------------- approvals
  approvals() { return this.call("/approvals"); }
  decide(id, allow) { return this.call("/decide", { id, allow }); }

  // ------------------------------------------------------------------ jobs
  addJob(title, payload = {}, owner = null) {
    return this.call("/jobs", { title, payload, owner });
  }
  jobs(state = null) { return this.call("/jobs/list", { state }); }
  claimJob(lease = null) {
    return this.call("/jobs/claim", lease ? { lease_s: lease } : {});
  }
  completeJob(id, result = null) { return this.call("/jobs/complete", { id, result }); }

  // ----------------------------------------------------------------- other
  trash() { return this.call("/trash"); }
  audit(lines = 200) { return this.call("/audit", { lines }); }
  tools() { return this.call("/tools"); }
  tool(name, args = {}) { return this.call("/tool", { name, args }); }
}
