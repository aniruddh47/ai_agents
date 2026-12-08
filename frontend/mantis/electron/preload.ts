import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("mantis", {
  selectWorkspace: (): Promise<string | null> => ipcRenderer.invoke("workspace:select"),
  newWindow: (): Promise<void> => ipcRenderer.invoke("window:new"),
  platform: (): Promise<string> => ipcRenderer.invoke("app:platform"),
});
