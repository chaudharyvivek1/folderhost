// The components. Written with createElement rather than JSX so the package
// ships without a build step - a React library that needs a bundler to be read
// is a React library nobody audits.

import { createElement as h, useCallback, useEffect, useMemo, useRef,
         useState } from "react";
import { useFolderhost, usePolling } from "./hooks.js";

const s = (style) => style;

const CARD = s({ background: "#14181d", border: "1px solid rgba(255,255,255,.08)",
                 borderRadius: 10, padding: 12, color: "#e6edf3",
                 font: "13px/1.5 -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" });
const MONO = s({ fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" });
const MUTED = s({ color: "#8b949e" });
const ROW = s({ display: "flex", alignItems: "center", gap: 8, padding: "6px 4px",
                borderBottom: "1px solid rgba(255,255,255,.06)" });

function Button({ children, onClick, disabled, tone = "plain" }) {
  const palette = { plain: ["rgba(255,255,255,.04)", "#e6edf3", "rgba(255,255,255,.08)"],
                    primary: ["rgba(110,231,183,.12)", "#6ee7b7", "rgba(110,231,183,.35)"],
                    danger: ["rgba(248,113,113,.10)", "#f87171", "rgba(248,113,113,.3)"] }[tone];
  return h("button", {
    type: "button", onClick, disabled,
    style: { background: palette[0], color: palette[1], border: `1px solid ${palette[2]}`,
             borderRadius: 7, padding: "5px 11px", font: "inherit", cursor: disabled ? "default" : "pointer",
             opacity: disabled ? 0.5 : 1 },
  }, children);
}

/** Pending approvals, with a countdown that ticks between polls. */
export function Approvals({ pollMs = 3000, onDecided = null, initial = null }) {
  const client = useFolderhost();
  const { data, error, reload } = usePolling(() => client.approvals(), [], pollMs, initial);
  const [busy, setBusy] = useState({});
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  const decide = useCallback(async (id, allow) => {
    setBusy((b) => ({ ...b, [id]: true }));
    try {
      await client.decide(id, allow);
      await reload();
      if (onDecided) onDecided(id, allow);
    } finally {
      setBusy((b) => ({ ...b, [id]: false }));
    }
  }, [client, reload, onDecided]);

  if (error) return h("div", { style: { ...CARD, color: "#f87171" } }, error.message);
  const pending = (data && data.pending) || [];
  if (!pending.length) {
    return h("div", { style: { ...CARD, ...MUTED } }, "Nothing waiting.");
  }
  return h("div", { style: CARD },
    pending.map((item) => h("div", { key: item.id, style: ROW },
      h("div", { style: { flex: 1, minWidth: 0 } },
        h("div", { style: MONO }, item.route),
        h("div", { style: { ...MUTED, fontSize: 12, overflow: "hidden",
                            textOverflow: "ellipsis", whiteSpace: "nowrap" } },
          item.summary || ""),
        h("div", { style: { ...MUTED, fontSize: 11 } },
          `${item.agent || "owner"} · ${Math.max(0, (item.expires_in_s || 0))}s left`)),
      h(Button, { tone: "primary", disabled: busy[item.id],
                  onClick: () => decide(item.id, true) }, "Allow"),
      h(Button, { tone: "danger", disabled: busy[item.id],
                  onClick: () => decide(item.id, false) }, "Deny"))));
}

/** A lazily expanded file tree. */
export function FileTree({ path = ".", onOpen = null, initial = null }) {
  const client = useFolderhost();
  const [open, setOpen] = useState({});
  const { data, error } = usePolling(() => client.list(path, 1), [path], 0, initial);
  if (error) return h("div", { style: { ...CARD, color: "#f87171" } }, error.message);
  const entries = (data && data.entries) || [];
  return h("div", { style: CARD },
    entries.map((entry) => h("div", { key: entry.path },
      h("div", {
        style: { ...ROW, cursor: "pointer" },
        onClick: () => {
          if (entry.type === "dir") setOpen((o) => ({ ...o, [entry.path]: !o[entry.path] }));
          else if (onOpen) onOpen(entry.path);
        },
      },
        h("span", { style: MUTED }, entry.type === "dir" ? (open[entry.path] ? "▾" : "▸") : "·"),
        h("span", { style: { flex: 1, ...MONO } }, entry.name),
        entry.type === "file" ? h("span", { style: { ...MUTED, fontSize: 11 } }, `${entry.size} B`) : null),
      open[entry.path]
        ? h("div", { style: { marginLeft: 14 } }, h(FileTree, { path: entry.path, onOpen }))
        : null)));
}

/** A textarea editor that will not clobber somebody else's write. */
export function Editor({ path, onSaved = null }) {
  const client = useFolderhost();
  const [text, setText] = useState("");
  const [version, setVersion] = useState(null);
  const [status, setStatus] = useState("");
  const [conflict, setConflict] = useState(false);

  const load = useCallback(async () => {
    setStatus("loading");
    const data = await client.read(path);
    setText(data.content || "");
    setVersion(data.sha256 || data.mtime_ns || null);
    setConflict(false);
    setStatus("");
  }, [client, path]);

  useEffect(() => { load().catch((e) => setStatus(e.message)); }, [load]);

  const save = useCallback(async (force = false) => {
    setStatus("saving");
    try {
      const body = { path, content: text };
      if (!force && version && String(version).length === 64) body.if_sha256 = version;
      else if (!force && version) body.if_mtime_ns = version;
      await client.write(path, text, body);
      await load();
      setStatus("saved");
      if (onSaved) onSaved(path);
    } catch (error) {
      if (error.status === 409) { setConflict(true); setStatus("changed on disk"); }
      else setStatus(error.message);
    }
  }, [client, path, text, version, load, onSaved]);

  return h("div", { style: CARD },
    h("div", { style: { ...ROW, borderBottom: "none" } },
      h("span", { style: { flex: 1, ...MONO } }, path),
      h("span", { style: { ...MUTED, fontSize: 11 } }, status),
      conflict ? h(Button, { onClick: load }, "Reload") : null,
      conflict ? h(Button, { tone: "danger", onClick: () => save(true) }, "Overwrite") : null,
      h(Button, { tone: "primary", onClick: () => save(false) }, "Save")),
    conflict
      ? h("div", { style: { color: "#e3b341", fontSize: 12, margin: "6px 0" } },
          "Changed on disk since you opened it.")
      : null,
    h("textarea", {
      value: text, spellCheck: false,
      onChange: (e) => setText(e.target.value),
      onKeyDown: (e) => { if ((e.metaKey || e.ctrlKey) && e.key === "s") { e.preventDefault(); save(false); } },
      style: { width: "100%", minHeight: 320, background: "#101418", color: "#e6edf3",
               border: "1px solid rgba(255,255,255,.08)", borderRadius: 8, padding: 10,
               ...MONO, resize: "vertical" },
    }));
}

/** One-shot command runner. Not a PTY, and it says so. */
export function Terminal({ cwd = ".", timeout = 60 }) {
  const client = useFolderhost();
  const [cmd, setCmd] = useState("");
  const [out, setOut] = useState([]);
  const [busy, setBusy] = useState(false);
  const history = useRef([]);
  const [at, setAt] = useState(-1);

  const run = useCallback(async () => {
    if (!cmd.trim() || busy) return;
    setBusy(true);
    history.current = [cmd, ...history.current].slice(0, 50);
    setAt(-1);
    try {
      const result = await client.exec(cmd, { cwd, timeout });
      setOut((lines) => [...lines, { cmd, result }].slice(-50));
      setCmd("");
    } catch (error) {
      setOut((lines) => [...lines, { cmd, error: error.message }].slice(-50));
    } finally {
      setBusy(false);
    }
  }, [client, cmd, cwd, timeout, busy]);

  return h("div", { style: CARD },
    h("div", { style: { display: "flex", gap: 8 } },
      h("input", {
        value: cmd, placeholder: "one-shot command — not an interactive PTY",
        onChange: (e) => setCmd(e.target.value),
        onKeyDown: (e) => {
          if (e.key === "Enter") run();
          if (e.key === "ArrowUp") {
            const next = Math.min(history.current.length - 1, at + 1);
            if (next >= 0) { setAt(next); setCmd(history.current[next]); }
          }
          if (e.key === "ArrowDown") {
            const next = at - 1;
            setAt(next);
            setCmd(next >= 0 ? history.current[next] : "");
          }
        },
        style: { flex: 1, background: "#101418", color: "#e6edf3", ...MONO,
                 border: "1px solid rgba(255,255,255,.08)", borderRadius: 7, padding: "7px 10px" },
      }),
      h(Button, { tone: "primary", onClick: run, disabled: busy }, busy ? "Running" : "Run")),
    h("pre", { style: { ...MONO, fontSize: 12, background: "#0b0d10", border: "1px solid rgba(255,255,255,.08)",
                        borderRadius: 8, padding: 10, marginTop: 8, maxHeight: 260, overflow: "auto",
                        whiteSpace: "pre-wrap" } },
      out.length
        ? out.map((entry, i) => h("div", { key: i },
            h("div", { style: MUTED }, `$ ${entry.cmd}`),
            entry.error
              ? h("div", { style: { color: "#f87171" } }, entry.error)
              : h("div", { style: { color: entry.result.exit_code === 0 ? "#cfd8e3" : "#fca5a5" } },
                  (entry.result.stdout || "") + (entry.result.stderr || ""))))
        : h("span", { style: MUTED }, "Nothing has run yet.")));
}

/** Running and spawned processes, with a stop button. */
export function ProcessList({ pollMs = 3000, initial = null }) {
  const client = useFolderhost();
  const { data, error, reload } = usePolling(() => client.processes(), [], pollMs, initial);
  if (error) return h("div", { style: { ...CARD, color: "#f87171" } }, error.message);
  const rows = (data && data.processes) || [];
  if (!rows.length) return h("div", { style: { ...CARD, ...MUTED } }, "Nothing running.");
  return h("div", { style: CARD }, rows.map((item) => h("div", { key: item.id, style: ROW },
    h("span", { style: { flex: 1, ...MONO, overflow: "hidden", textOverflow: "ellipsis" } },
      `${item.name || item.id} · ${item.cmd}`),
    h("span", { style: { ...MUTED, fontSize: 11 } }, item.running ? `${item.age_s}s` : `exit ${item.exit_code}`),
    item.running
      ? h(Button, { tone: "danger", onClick: async () => { await client.kill(item.id); reload(); } }, "Stop")
      : null)));
}

/** The tail of the audit log. */
export function AuditLog({ lines = 200, pollMs = 0, initial = null }) {
  const client = useFolderhost();
  const { data, error } = usePolling(() => client.audit(lines), [lines], pollMs, initial);
  if (error) return h("div", { style: { ...CARD, color: "#f87171" } }, error.message);
  const entries = ((data && data.entries) || []).slice().reverse();
  if (!entries.length) return h("div", { style: { ...CARD, ...MUTED } }, "No records.");
  return h("div", { style: { ...CARD, maxHeight: 340, overflow: "auto" } },
    entries.map((entry, i) => h("div", { key: i, style: { ...ROW, ...MONO, fontSize: 12 } },
      h("span", { style: { ...MUTED, width: 150, flexShrink: 0 } }, entry.ts || ""),
      h("span", { style: { width: 130, flexShrink: 0 } }, entry.action || ""),
      h("span", { style: { flex: 1, ...MUTED, overflow: "hidden", textOverflow: "ellipsis" } },
        entry.path || entry.cmd || entry.id || ""))));
}

/** Workspace picker: switches the whole tree when it changes. */
export function WorkspacePicker({ onChange = null }) {
  const client = useFolderhost();
  const { data } = usePolling(() => client.workspaces(), [], 0);
  const [current, setCurrent] = useState(null);
  const spaces = (data && data.workspaces) || [];
  const active = current || (data && data.current) || null;

  useEffect(() => { if (onChange && active) onChange(active); }, [active, onChange]);

  return h("select", {
    value: active || "",
    onChange: (e) => setCurrent(e.target.value),
    style: { ...CARD, padding: "6px 8px", width: "100%" },
  }, spaces.map((space) => h("option", { key: space.id, value: space.id },
    `${space.label || space.id} · ${space.role}`)));
}
