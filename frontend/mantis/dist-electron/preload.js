"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
electron_1.contextBridge.exposeInMainWorld("mantis", {
    selectWorkspace: () => electron_1.ipcRenderer.invoke("workspace:select"),
    newWindow: () => electron_1.ipcRenderer.invoke("window:new"),
    platform: () => electron_1.ipcRenderer.invoke("app:platform"),
    sessionToken: () => electron_1.ipcRenderer.invoke("session:token"),
    setTitle: (title) => { electron_1.ipcRenderer.send("window:title", title); },
});
