const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("moonshineDesktop", {
  minimizeWindow: () => ipcRenderer.invoke("overlay-minimize"),
  closeWindow: () => ipcRenderer.invoke("overlay-close")
});
