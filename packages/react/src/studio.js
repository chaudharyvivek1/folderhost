// The whole dashboard in one component: what /studio serves, as React.

import { createElement as h, useState } from "react";
import { useFolderhost, usePolling } from "./hooks.js";
import { Approvals, AuditLog, Editor, FileTree, ProcessList, Terminal,
         WorkspacePicker } from "./components.js";

const PANE = { background: "#0b0d10", border: "1px solid rgba(255,255,255,.08)",
               borderRadius: 10, padding: 10, color: "#e6edf3",
               font: "13px/1.5 -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" };

export function Studio({ height = 720, onOpen = null }) {
  const client = useFolderhost();
  const [openPath, setOpenPath] = useState(null);
  const info = usePolling(() => client.info(), [], 0);

  return h("div", { style: { display: "grid", gridTemplateRows: "auto 1fr", gap: 10,
                             height, ...PANE } },
    h("div", { style: { display: "flex", gap: 10, alignItems: "center" } },
      h("strong", null, "folderhost"),
      h("span", { style: { color: "#8b949e", fontSize: 12 } },
        (info.data && info.data.version) || ""),
      h("span", { style: { flex: 1 } }),
      h("span", { style: { color: info.data && info.data.elevated ? "#f87171" : "#6ee7b7",
                           fontSize: 12 } },
        info.data ? (info.data.elevated ? "elevated" : "unprivileged") : "")),
    h("div", { style: { display: "grid", gridTemplateColumns: "260px 1fr", gap: 10,
                        minHeight: 0 } },
      h("div", { style: { display: "grid", gridTemplateRows: "auto 1fr auto", gap: 10,
                          minHeight: 0 } },
        h(WorkspacePicker, { onChange: () => {} }),
        h("div", { style: { overflow: "auto", minHeight: 0 } },
          h(FileTree, { onOpen: (path) => { setOpenPath(path); if (onOpen) onOpen(path); } })),
        h(Approvals, {})),
      h("div", { style: { display: "grid", gridTemplateRows: "1fr 260px", gap: 10, minHeight: 0 } },
        openPath ? h(Editor, { path: openPath }) : h("div", { style: { ...PANE, color: "#8b949e" } },
          "Pick a file on the left."),
        h(Terminal, {}))));
}
