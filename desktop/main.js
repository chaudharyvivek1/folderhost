// Folderhost Desktop: one window, several machines.
//
// Each device gets its own webview partition, so the token a device is given
// lives in that device's storage and nowhere else. The device list is a JSON
// file in the app's own data directory, written 0600 on POSIX.

const { app, BrowserWindow, ipcMain, session, shell } = require("electron");
const { readFileSync, writeFileSync, mkdirSync, existsSync } = require("node:fs");
const { join, dirname } = require("node:path");
const { randomUUID } = require("node:crypto");

const statePath = () => join(app.getPath("userData"), "devices.json");

function readState() {
  try {
    return JSON.parse(readFileSync(statePath(), "utf8"));
  } catch {
    return { devices: [], panes: [null, null] };
  }
}

function writeState(state) {
  mkdirSync(dirname(statePath()), { recursive: true });
  writeFileSync(statePath(), JSON.stringify(state, null, 2), { mode: 0o600 });
}

function normalise(input) {
  const url = String(input.url || "").trim().replace(/\/+$/, "");
  const token = String(input.token || "").trim();
  const name = String(input.name || "").trim();
  if (!/^https?:\/\//.test(url)) throw new Error("the URL must start with http:// or https://");
  if (!token) throw new Error("a token is required");
  return { id: input.id || randomUUID(), name: name || url.replace(/^https?:\/\//, ""),
           url, token };
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1440, height: 900, backgroundColor: "#0b0d10",
    title: "Folderhost",
    webPreferences: {
      preload: join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,          // the preload needs ipcRenderer; the page still gets nothing
      webviewTag: true,
    },
  });

  // A link inside a device page must not become a navigation of the shell.
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });

  win.loadFile(join(__dirname, "renderer", "index.html"));
  return win;
}

app.whenReady().then(() => {
  createWindow();

  ipcMain.handle("devices:list", () => {
    const state = readState();
    // The renderer never needs the token to display a device.
    return state.devices.map(({ id, name, url }) => ({ id, name, url }));
  });

  ipcMain.handle("devices:add", (_event, input) => {
    const state = readState();
    const device = normalise(input || {});
    state.devices = [...state.devices.filter((d) => d.id !== device.id), device];
    writeState(state);
    return state.devices.map(({ id, name, url }) => ({ id, name, url }));
  });

  ipcMain.handle("devices:remove", (_event, id) => {
    const state = readState();
    state.devices = state.devices.filter((d) => d.id !== id);
    state.panes = state.panes.map((pane) => (pane === id ? null : pane));
    writeState(state);
    return state.devices.map(({ id, name, url }) => ({ id, name, url }));
  });

  ipcMain.handle("panes:get", () => {
    const state = readState();
    return { panes: state.panes, devices: state.devices.map(({ id, name, url }) => ({ id, name, url })) };
  });

  ipcMain.handle("panes:set", (_event, { pane, id }) => {
    const state = readState();
    state.panes[pane] = id;
    writeState(state);
    return state.panes;
  });

  // The token for one device, fetched by the page for that device only.
  ipcMain.handle("device:secret", (_event, id) => {
    const device = readState().devices.find((d) => d.id === id);
    return device ? { url: device.url, token: device.token } : null;
  });
});

app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
app.on("activate", () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });
