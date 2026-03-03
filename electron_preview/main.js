const { app, BrowserWindow, ipcMain, screen } = require("electron");
const path = require("path");

function getPreviewUrl() {
  const arg = process.argv.find((value) => value.startsWith("--preview-url="));
  if (arg) return arg.slice("--preview-url=".length);
  return process.env.MOONSHINE_PREVIEW_URL || "http://127.0.0.1:8765/?mode=electron";
}

function createWindow() {
  const display = screen.getPrimaryDisplay();
  const width = Math.min(430, Math.floor(display.workArea.width * 0.46));
  const height = 104;
  const x = display.workArea.x + Math.floor((display.workArea.width - width) / 2);
  const y = display.workArea.y + display.workArea.height - height - 18;

  const window = new BrowserWindow({
    width,
    height,
    x,
    y,
    frame: false,
    transparent: true,
    backgroundColor: "#00000000",
    hasShadow: false,
    resizable: false,
    movable: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    titleBarStyle: "hidden",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false
    }
  });

  window.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  window.setAlwaysOnTop(true, "screen-saver");
  window.loadURL(getPreviewUrl());

  ipcMain.handle("overlay-minimize", () => {
    window.minimize();
  });

  ipcMain.handle("overlay-close", () => {
    window.close();
  });
}

app.whenReady().then(createWindow);

app.on("window-all-closed", () => {
  app.quit();
});
