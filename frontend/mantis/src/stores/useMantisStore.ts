import { create } from "zustand";
import type { ChatMessage, MantisMode, View } from "../types/models";

export interface OpenTab {
  path: string;
  content: string;
  language: string;
  dirty: boolean;
  kind?: "text" | "image" | "binary";
  previewUrl?: string;
  previewMessage?: string;
}

interface MantisState {
  theme: "dark" | "light";
  view: View;
  mode: MantisMode;
  workspaceId: string | null;
  workspaceName: string | null;
  files: { path: string; kind: "file" | "directory"; size: number }[];
  tabs: OpenTab[];
  activePath: string | null;
  messages: ChatMessage[];
  setTheme: (theme: "dark" | "light") => void;
  setView: (view: View) => void;
  setMode: (mode: MantisMode) => void;
  setWorkspace: (workspaceId: string, workspaceName: string, files: MantisState["files"]) => void;
  setFiles: (files: MantisState["files"]) => void;
  openTab: (tab: OpenTab) => void;
  updateTab: (path: string, content: string) => void;
  closeTab: (path: string) => void;
  setTabLanguage: (path: string, language: string) => void;
  renameTabs: (source: string, destination: string) => void;
  removeTabsUnder: (path: string) => void;
  addMessage: (message: ChatMessage) => void;
  clearMessages: () => void;
  clearWorkspace: () => void;
  editorFontSize: number;
  wordWrap: "on" | "off";
  setEditorFontSize: (size: number) => void;
  setWordWrap: (value: "on" | "off") => void;
  showExcluded: boolean;
  setShowExcluded: (value: boolean) => void;
}

const savedSettings = (() => {
  try {
    return typeof localStorage === "undefined" ? {} : JSON.parse(localStorage.getItem("mantis-settings") ?? "{}");
  } catch {
    return {};
  }
})();

export const useMantisStore = create<MantisState>((set) => ({
  theme: "light",
  view: "explorer",
  mode: "ask",
  workspaceId: null,
  workspaceName: null,
  files: [],
  tabs: [],
  activePath: null,
  messages: [],
  editorFontSize: typeof savedSettings.editorFontSize === "number" ? savedSettings.editorFontSize : 13,
  wordWrap: savedSettings.wordWrap === "off" ? "off" : "on",
  showExcluded: savedSettings.showExcluded === true,
  setTheme: (theme) => set({ theme }),
  setView: (view) => set({ view }),
  setMode: (mode) => set({ mode }),
  setWorkspace: (workspaceId, workspaceName, files) => set({ workspaceId, workspaceName, files, tabs: [], activePath: null, messages: [] }),
  setFiles: (files) => set({ files }),
  clearWorkspace: () => set({ workspaceId: null, workspaceName: null, files: [], tabs: [], activePath: null, messages: [] }),
  openTab: (tab) => set((state) => {
    const normalized = { ...tab, path: tab.path.replace(/\\/g, "/").replace(/^\.\//, "") };
    const exists = state.tabs.some((item) => item.path === normalized.path);
    return { tabs: exists ? state.tabs : [...state.tabs, normalized], activePath: normalized.path };
  }),
  updateTab: (path, content) => set((state) => ({ tabs: state.tabs.map((tab) => (tab.path === path ? { ...tab, content, dirty: true } : tab)) })),
  closeTab: (path) =>
    set((state) => {
      const tabs = state.tabs.filter((tab) => tab.path !== path);
      return { tabs, activePath: state.activePath === path ? tabs[tabs.length - 1]?.path ?? null : state.activePath };
    }),
  setTabLanguage: (path, language) => set((state) => ({ tabs: state.tabs.map((tab) => tab.path === path ? { ...tab, language } : tab) })),
  renameTabs: (source, destination) => set((state) => {
    const normalizedSource = source.replace(/\\/g, "/").replace(/^\.\//, "");
    const normalizedDestination = destination.replace(/\\/g, "/").replace(/^\.\//, "");
    const rename = (path: string) => path === normalizedSource || path.startsWith(`${normalizedSource}/`) ? `${normalizedDestination}${path.slice(normalizedSource.length)}` : path;
    return { tabs: state.tabs.map((tab) => ({ ...tab, path: rename(tab.path) })), activePath: state.activePath ? rename(state.activePath) : null };
  }),
  removeTabsUnder: (path) => set((state) => {
    const normalized = path.replace(/\\/g, "/").replace(/^\.\//, "");
    const tabs = state.tabs.filter((tab) => tab.path !== normalized && !tab.path.startsWith(`${normalized}/`));
    return { tabs, activePath: tabs.some((tab) => tab.path === state.activePath) ? state.activePath : tabs[tabs.length - 1]?.path ?? null };
  }),
  addMessage: (message) => set((state) => ({ messages: [...state.messages, message] })),
  clearMessages: () => set({ messages: [] }),
  setEditorFontSize: (editorFontSize) => set((state) => { if (typeof localStorage !== "undefined") localStorage.setItem("mantis-settings", JSON.stringify({ editorFontSize, wordWrap: state.wordWrap, showExcluded: state.showExcluded })); return { editorFontSize }; }),
  setWordWrap: (wordWrap) => set((state) => { if (typeof localStorage !== "undefined") localStorage.setItem("mantis-settings", JSON.stringify({ editorFontSize: state.editorFontSize, wordWrap, showExcluded: state.showExcluded })); return { wordWrap }; }),
  setShowExcluded: (showExcluded) => set((state) => { if (typeof localStorage !== "undefined") localStorage.setItem("mantis-settings", JSON.stringify({ editorFontSize: state.editorFontSize, wordWrap: state.wordWrap, showExcluded })); return { showExcluded }; }),
}));
