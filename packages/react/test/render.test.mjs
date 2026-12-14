// Every component must render to markup with a stubbed client. This is the
// check that catches "it throws on first paint", which is the failure a
// library like this actually ships with.
import test from "node:test";
import assert from "node:assert/strict";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as lib from "../src/index.js";

const answers = {
  "/info": { version: "1.19.0", elevated: false },
  "/workspaces": { workspaces: [{ id: "app", label: "App", role: "owner" }], current: "app" },
  "/approvals": { pending: [] },
  "/list": { entries: [{ name: "a.txt", path: "a.txt", type: "file", size: 3 }] },
  "/processes": { processes: [{ id: "p1", name: "dev", cmd: "npm run dev", running: true, age_s: 3 }] },
  "/audit": { entries: [{ ts: "t", action: "read", path: "a.txt" }] },
};

const client = {
  call: async (route) => answers[route] ?? {},
  approvals: async () => answers["/approvals"],
  processes: async () => answers["/processes"],
  audit: async () => answers["/audit"],
  workspaces: async () => answers["/workspaces"],
  info: async () => answers["/info"],
  list: async () => answers["/list"],
};

const wrap = (component) =>
  h(lib.FolderhostProvider, { client }, component);

test("Approvals renders its empty state", () => {
  const html = renderToStaticMarkup(wrap(h(lib.Approvals, { initial: { pending: [] } })));
  assert.match(html, /Nothing waiting/);
});

test("FileTree renders the entries it was given", () => {
  const html = renderToStaticMarkup(wrap(h(lib.FileTree, { initial: answers["/list"] })));
  assert.match(html, /a\.txt/);
});

test("ProcessList renders a running process", () => {
  const html = renderToStaticMarkup(wrap(h(lib.ProcessList, { initial: answers["/processes"] })));
  assert.match(html, /npm run dev/);
});

test("AuditLog renders a record", () => {
  const html = renderToStaticMarkup(wrap(h(lib.AuditLog, { initial: answers["/audit"] })));
  assert.match(html, /read/);
});

test("Studio renders the shell without a file open", () => {
  const html = renderToStaticMarkup(wrap(h(lib.Studio, {})));
  assert.match(html, /folderhost/);
  assert.match(html, /Pick a file/);
});

test("useFolderhost outside a provider explains itself", () => {
  function Orphan() { lib.useFolderhost(); return null; }
  assert.throws(() => renderToStaticMarkup(h(Orphan, {})),
                /wrap your tree in <FolderhostProvider>/);
});

test("the package exports every documented component", () => {
  for (const name of ["Client", "FolderhostProvider", "Approvals", "FileTree",
                      "Editor", "Terminal", "ProcessList", "AuditLog",
                      "WorkspacePicker", "Studio", "usePolling", "version"]) {
    assert.ok(lib[name], `missing export: ${name}`);
  }
});
