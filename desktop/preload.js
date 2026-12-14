// The only bridge between the page and the main process. Nothing else crosses:
// no `require`, no `fs`, no `ipcRenderer` handed to the renderer wholesale.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("folderhostDesktop", {
  listDevices: () => ipcRenderer.invoke("devices:list"),
  addDevice: (device) => ipcRenderer.invoke("devices:add", device),
  removeDevice: (id) => ipcRenderer.invoke("devices:remove", id),
  setPane: (pane, id) => ipcRenderer.invoke("panes:set", { pane, id }),
  getLayout: () => ipcRenderer.invoke("panes:get"),
  deviceSecret: (id) => ipcRenderer.invoke("device:secret", id),
  platform: process.platform,
});
