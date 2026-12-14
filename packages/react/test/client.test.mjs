// The transport, against a fake fetch. No server, no DOM, no network.
import test from "node:test";
import assert from "node:assert/strict";
import { Client, FolderhostError } from "../src/client.js";

function fakeFetch(handler) {
  const calls = [];
  const impl = async (url, init) => {
    calls.push({ url, init });
    const { status = 200, body = {} } = handler(url, init) || {};
    return {
      ok: status >= 200 && status < 300,
      status,
      statusText: String(status),
      text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
    };
  };
  impl.calls = calls;
  return impl;
}

test("sends the token as a bearer header and the workspace when set", async () => {
  const fetchImpl = fakeFetch(() => ({ body: { ok: true } }));
  const client = new Client({ url: "https://box.example.com/", token: "tok",
                              workspace: "app", fetchImpl });
  await client.info();
  const [{ url, init }] = fetchImpl.calls;
  assert.equal(url, "https://box.example.com/info");
  assert.equal(init.headers.Authorization, "Bearer tok");
  assert.equal(init.headers["X-Folderhost-Workspace"], "app");
  assert.equal(init.method, "POST");
});

test("no workspace header when none was given", async () => {
  const fetchImpl = fakeFetch(() => ({ body: {} }));
  await new Client({ url: "https://x", token: "t", fetchImpl }).info();
  assert.equal(fetchImpl.calls[0].init.headers["X-Folderhost-Workspace"], undefined);
});

test("a non-2xx answer raises with the server's own detail", async () => {
  const fetchImpl = fakeFetch(() => ({ status: 403, body: { detail: "cannot write" } }));
  const client = new Client({ url: "https://x", token: "t", fetchImpl });
  await assert.rejects(() => client.write("a.txt", "b"), (error) => {
    assert.ok(error instanceof FolderhostError);
    assert.equal(error.status, 403);
    assert.equal(error.detail, "cannot write");
    return true;
  });
});

test("with() returns a client for another workspace, same token", async () => {
  const fetchImpl = fakeFetch(() => ({ body: {} }));
  const base = new Client({ url: "https://x", token: "t", fetchImpl });
  const other = base.with("docs");
  await other.list(".");
  assert.equal(fetchImpl.calls[0].init.headers["X-Folderhost-Workspace"], "docs");
  assert.equal(base.workspace, null);
});

test("a body that is not JSON does not crash the call", async () => {
  const fetchImpl = fakeFetch(() => ({ body: "<html>oops</html>" }));
  const data = await new Client({ url: "https://x", token: "t", fetchImpl }).info();
  assert.equal(data.raw, "<html>oops</html>");
});

test("a route is never doubled up with a leading slash", async () => {
  const fetchImpl = fakeFetch(() => ({ body: {} }));
  const client = new Client({ url: "https://x", token: "t", fetchImpl });
  await client.call("read", { path: "a" });
  assert.equal(fetchImpl.calls[0].url, "https://x/read");
});
