import { create } from "zustand";
import { api } from "../services/api";
import type { ChatMessage, EditorProblem, MantisMode, View } from "../types/models";
import { AGENT_NAME } from "../brand";

export interface OpenTab {
  path: string;
  content: string;
  language: string;
  dirty: boolean;
  kind?: "text" | "image" | "binary";
  previewUrl?: string;
  previewMessage?: string;
  pinned?: boolean;
  group?: "primary" | "secondary";
  cursorLine?: number;
  cursorColumn?: number;
  scrollTop?: number;
}

export type AutoSaveMode = "off" | "afterDelay" | "onFocusChange";
export type EditorTheme = "light";

interface MantisState {
  theme: EditorTheme;
  view: View;
  mode: MantisMode;
  workspaceId: string | null;
  workspaceName: string | null;
  workspacePath: string | null;
  files: { path: string; kind: "file" | "directory"; size: number }[];
  tabs: OpenTab[];
  activePath: string | null;
  secondaryActivePath: string | null;
  splitDirection: "vertical" | "horizontal" | null;
  closedTabs: OpenTab[];
  selection: string;
  messages: ChatMessage[];
  conversationId: string | null;
  gitRefreshToken: number;
  problems: EditorProblem[];
  setTheme: (theme: EditorTheme) => void;
  setView: (view: View) => void;
  setMode: (mode: MantisMode) => void;
  setWorkspace: (workspaceId: string, workspaceName: string, files: MantisState["files"], workspacePath?: string) => void;
  setWorkspacePath: (workspacePath: string) => void;
  setFiles: (files: MantisState["files"]) => void;
  openTab: (tab: OpenTab) => void;
  focusTab: (path: string) => void;
  refreshTab: (path: string) => Promise<void>;
  updateTab: (path: string, content: string) => void;
  replaceTab: (tab: OpenTab) => void;
  setSelection: (selection: string) => void;
  closeTab: (path: string) => void;
  reopenClosedTab: () => void;
  closeOthers: (path: string) => void;
  closeToRight: (path: string) => void;
  closeAll: () => void;
  reorderTabs: (fromPath: string, toPath: string) => void;
  togglePinned: (path: string) => void;
  setSplitDirection: (direction: "vertical" | "horizontal" | null) => void;
  setSecondaryActivePath: (path: string | null) => void;
  setTabLanguage: (path: string, language: string) => void;
  renameTabs: (source: string, destination: string) => void;
  removeTabsUnder: (path: string) => void;
  addMessage: (message: ChatMessage) => Promise<void>;
  clearMessages: () => Promise<void>;
  setMessages: (messages: ChatMessage[]) => void;
  setConversation: (conversationId: string | null) => void;
  setProblemsForFile: (path: string, problems: EditorProblem[]) => void;
  clearWorkspace: () => void;
  editorFontSize: number;
  editorFontFamily: string;
  tabSize: number;
  insertSpaces: boolean;
  autoSave: AutoSaveMode;
  formatOnSave: boolean;
  minimap: boolean;
  wordWrap: "on" | "off";
  renderWhitespace: "none" | "boundary" | "all";
  bracketPairColorization: boolean;
  indentGuides: boolean;
  stickyScroll: boolean;
  terminalFontSize: number;
  eol: "LF" | "CRLF";
  setEditorFontSize: (size: number) => void;
  setEditorSetting: <K extends keyof EditorSettings>(key: K, value: EditorSettings[K]) => void;
  setWordWrap: (value: "on" | "off") => void;
  showExcluded: boolean;
  setShowExcluded: (value: boolean) => void;
  refreshGit: () => void;
}

type EditorSettings = {
  theme: EditorTheme;
  editorFontSize: number;
  editorFontFamily: string;
  tabSize: number;
  insertSpaces: boolean;
  autoSave: AutoSaveMode;
  formatOnSave: boolean;
  minimap: boolean;
  wordWrap: "on" | "off";
  renderWhitespace: "none" | "boundary" | "all";
  bracketPairColorization: boolean;
  indentGuides: boolean;
  stickyScroll: boolean;
  terminalFontSize: number;
  eol: "LF" | "CRLF";
  showExcluded: boolean;
};

let persistenceQueue: Promise<void> = Promise.resolve();

function enqueuePersistence(operation: () => Promise<void>): Promise<void> {
  const next = persistenceQueue.then(operation, operation);
  persistenceQueue = next.catch(() => undefined);
  return next;
}

const savedSettings = (() => {
  try {
    return typeof localStorage === "undefined" ? {} : JSON.parse(localStorage.getItem("mantis-settings") ?? "{}");
  } catch {
    return {};
  }
})();

const setting = <K extends keyof EditorSettings>(key: K, fallback: EditorSettings[K]): EditorSettings[K] => {
  const value = (savedSettings as Partial<EditorSettings>)[key];
  return value === undefined ? fallback : value as EditorSettings[K];
};

function sessionKey(workspacePath: string): string {
  return `mantis-session:${workspacePath}`;
}

export const ACTIVE_WORKSPACE_STORAGE_KEY = "mantis-active-workspace";

function saveSettings(state: MantisState, patch: Partial<EditorSettings>): void {
  if (typeof localStorage === "undefined") return;
  localStorage.setItem("mantis-settings", JSON.stringify({
    theme: state.theme, editorFontSize: state.editorFontSize, editorFontFamily: state.editorFontFamily,
    tabSize: state.tabSize, insertSpaces: state.insertSpaces, autoSave: state.autoSave,
    formatOnSave: state.formatOnSave, minimap: state.minimap, wordWrap: state.wordWrap,
    renderWhitespace: state.renderWhitespace, bracketPairColorization: state.bracketPairColorization,
    indentGuides: state.indentGuides, stickyScroll: state.stickyScroll, terminalFontSize: state.terminalFontSize,
    eol: state.eol, showExcluded: state.showExcluded, ...patch,
  }));
}

function saveSession(state: MantisState): void {
  if (typeof localStorage === "undefined" || !state.workspacePath) return;
  localStorage.setItem(sessionKey(state.workspacePath), JSON.stringify({
    tabs: state.tabs, activePath: state.activePath, secondaryActivePath: state.secondaryActivePath,
    splitDirection: state.splitDirection,
  }));
}

export const useMantisStore = create<MantisState>((set, get) => ({
  theme: setting("theme", "light"),
  view: "explorer",
  mode: "ask",
  workspaceId: null,
  workspaceName: null,
  workspacePath: null,
  files: [],
  tabs: [],
  activePath: null,
  secondaryActivePath: null,
  splitDirection: null,
  closedTabs: [],
  selection: "",
  messages: [],
  conversationId: null,
  gitRefreshToken: 0,
  problems: [],
  editorFontSize: setting("editorFontSize", 13),
  editorFontFamily: setting("editorFontFamily", "Cascadia Code, Consolas, monospace"),
  tabSize: setting("tabSize", 4),
  insertSpaces: setting("insertSpaces", true),
  autoSave: setting("autoSave", "off"),
  formatOnSave: setting("formatOnSave", false),
  minimap: setting("minimap", false),
  wordWrap: setting("wordWrap", "on"),
  renderWhitespace: setting("renderWhitespace", "none"),
  bracketPairColorization: setting("bracketPairColorization", true),
  indentGuides: setting("indentGuides", true),
  stickyScroll: setting("stickyScroll", false),
  terminalFontSize: setting("terminalFontSize", 12),
  eol: setting("eol", "LF"),
  showExcluded: setting("showExcluded", false),
  setTheme: (theme) => set((state) => { saveSettings(state, { theme }); return { theme }; }),
  setView: (view) => set({ view }),
  setMode: (mode) => set({ mode }),
  setWorkspace: (workspaceId, workspaceName, files, workspacePath) => {
    saveSession(get());
    let session: Partial<Pick<MantisState, "tabs" | "activePath" | "secondaryActivePath" | "splitDirection">> = {};
    if (typeof localStorage !== "undefined" && workspacePath) {
      try { session = JSON.parse(localStorage.getItem(sessionKey(workspacePath)) ?? "{}"); } catch { session = {}; }
      localStorage.setItem(ACTIVE_WORKSPACE_STORAGE_KEY, JSON.stringify({ workspace_id: workspaceId, workspace_name: workspaceName, workspace_path: workspacePath }));
    }
    set({ workspaceId, workspaceName, workspacePath: workspacePath ?? null, files, tabs: session.tabs ?? [], activePath: session.activePath ?? null, secondaryActivePath: session.secondaryActivePath ?? null, splitDirection: session.splitDirection ?? null, closedTabs: [], selection: "", messages: [], conversationId: null, problems: [] });
  },
  setWorkspacePath: (workspacePath) => set((state) => { const normalized = workspacePath.trim(); saveSession(state); let session: Partial<Pick<MantisState, "tabs" | "activePath" | "secondaryActivePath" | "splitDirection">> = {}; if (typeof localStorage !== "undefined") { try { session = JSON.parse(localStorage.getItem(sessionKey(normalized)) ?? "{}"); } catch { session = {}; } } return { workspacePath: normalized, tabs: session.tabs ?? state.tabs, activePath: session.activePath ?? state.activePath, secondaryActivePath: session.secondaryActivePath ?? state.secondaryActivePath, splitDirection: session.splitDirection ?? state.splitDirection }; }),
  setFiles: (files) => set({ files }),
  clearWorkspace: () => set((state) => { saveSession(state); if (typeof localStorage !== "undefined") localStorage.setItem(ACTIVE_WORKSPACE_STORAGE_KEY, "closed"); return { workspaceId: null, workspaceName: null, workspacePath: null, files: [], tabs: [], activePath: null, secondaryActivePath: null, splitDirection: null, closedTabs: [], selection: "", messages: [], conversationId: null, problems: [] }; }),
  openTab: (tab) => {
    const normalized = { ...tab, path: tab.path.replace(/\\/g, "/").replace(/^\.\//, "") };
    const existing = get().tabs.find((item) => item.path === normalized.path);
    set((state) => { const next = { tabs: existing ? state.tabs : [...state.tabs, normalized], activePath: normalized.path }; saveSession({ ...state, ...next }); return next; });
    if (existing && !existing.dirty) void get().refreshTab(normalized.path);
  },
  focusTab: (path) => {
    const normalized = path.replace(/\\/g, "/").replace(/^\.\//, "");
    set((state) => { const next = { activePath: normalized }; saveSession({ ...state, ...next }); return next; });
    const tab = get().tabs.find((item) => item.path === normalized);
    if (tab && !tab.dirty) void get().refreshTab(normalized);
  },
  refreshTab: async (path) => {
    const workspaceId = get().workspaceId;
    const normalized = path.replace(/\\/g, "/").replace(/^\.\//, "");
    if (!workspaceId) return;
    const preview = await api.previewFile(workspaceId, normalized);
    set((state) => {
      const current = state.tabs.find((item) => item.path === normalized);
      if (!current || current.dirty) return {};
      const refreshed: OpenTab = {
        path: preview.path,
        content: preview.content ?? "",
        language: preview.language,
        dirty: false,
        kind: preview.kind,
        previewUrl: preview.kind === "image" ? preview.content ?? undefined : undefined,
        previewMessage: preview.message ?? undefined,
      };
      return { tabs: state.tabs.map((item) => item.path === normalized ? refreshed : item) };
    });
  },
  updateTab: (path, content) => set((state) => { const next = { tabs: state.tabs.map((tab) => (tab.path === path ? { ...tab, content, dirty: true } : tab)) }; saveSession({ ...state, ...next }); return next; }),
  replaceTab: (tab) => set((state) => { const normalized = { ...tab, path: tab.path.replace(/\\/g, "/").replace(/^\.\//, "") }; return { tabs: state.tabs.some((item) => item.path === normalized.path) ? state.tabs.map((item) => item.path === normalized.path ? normalized : item) : [...state.tabs, normalized], activePath: normalized.path }; }),
  setSelection: (selection) => set({ selection }),
  closeTab: (path) =>
    set((state) => {
      const tabs = state.tabs.filter((tab) => tab.path !== path);
      const next = { tabs, closedTabs: [state.tabs.find((tab) => tab.path === path), ...state.closedTabs].filter(Boolean).slice(0, 20) as OpenTab[], activePath: state.activePath === path ? tabs[tabs.length - 1]?.path ?? null : state.activePath };
      saveSession({ ...state, ...next });
      return next;
    }),
  reopenClosedTab: () => set((state) => { const [tab, ...closedTabs] = state.closedTabs; if (!tab) return {}; const next = { tabs: [...state.tabs, tab], closedTabs, activePath: tab.path }; saveSession({ ...state, ...next }); return next; }),
  closeOthers: (path) => set((state) => { const next = { tabs: state.tabs.filter((tab) => tab.path === path || tab.pinned), activePath: path }; saveSession({ ...state, ...next }); return next; }),
  closeToRight: (path) => set((state) => { const index = state.tabs.findIndex((tab) => tab.path === path); if (index < 0) return {}; const next = { tabs: state.tabs.slice(0, index + 1), activePath: state.tabs.some((tab) => tab.path === state.activePath && state.tabs.indexOf(tab) <= index) ? state.activePath : path }; saveSession({ ...state, ...next }); return next; }),
  closeAll: () => set((state) => { const next = { tabs: state.tabs.filter((tab) => tab.pinned), activePath: state.tabs.find((tab) => tab.pinned)?.path ?? null }; saveSession({ ...state, ...next }); return next; }),
  reorderTabs: (fromPath, toPath) => set((state) => { const tabs = [...state.tabs]; const from = tabs.findIndex((tab) => tab.path === fromPath); const to = tabs.findIndex((tab) => tab.path === toPath); if (from < 0 || to < 0 || from === to) return {}; const [moved] = tabs.splice(from, 1); tabs.splice(to, 0, moved); const next = { tabs }; saveSession({ ...state, ...next }); return next; }),
  togglePinned: (path) => set((state) => { const next = { tabs: state.tabs.map((tab) => tab.path === path ? { ...tab, pinned: !tab.pinned } : tab) }; saveSession({ ...state, ...next }); return next; }),
  setSplitDirection: (splitDirection) => set((state) => { const next = { splitDirection }; saveSession({ ...state, ...next }); return next; }),
  setSecondaryActivePath: (secondaryActivePath) => set((state) => { const next = { secondaryActivePath }; saveSession({ ...state, ...next }); return next; }),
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
  addMessage: (message) => {
    set((state) => ({ messages: [...state.messages, message] }));
    return enqueuePersistence(async () => {
      let conversationId = get().conversationId;
      if (!conversationId) {
        const conversation = await api.createConversation(`${AGENT_NAME} conversation`, get().workspaceId ?? undefined);
        conversationId = conversation.conversation_id;
        set({ conversationId });
      }
      await api.appendConversationMessage(conversationId, { role: message.role, content: message.content, model: message.model, latency_ms: message.latencyMs });
    });
  },
  clearMessages: () => enqueuePersistence(async () => {
    const conversationId = get().conversationId;
    if (conversationId) await api.clearConversation(conversationId);
    set({ messages: [] });
  }),
  setMessages: (messages) => set({ messages }),
  setConversation: (conversationId) => set({ conversationId }),
  setProblemsForFile: (path, problems) => set((state) => ({ problems: [...state.problems.filter((problem) => problem.path !== path), ...problems] })),
  setEditorFontSize: (editorFontSize) => set((state) => { saveSettings(state, { editorFontSize }); return { editorFontSize }; }),
  setWordWrap: (wordWrap) => set((state) => { saveSettings(state, { wordWrap }); return { wordWrap }; }),
  setEditorSetting: (key, value) => set((state) => { saveSettings(state, { [key]: value }); return { [key]: value } as Partial<MantisState>; }),
  setShowExcluded: (showExcluded) => set((state) => { saveSettings(state, { showExcluded }); return { showExcluded }; }),
  refreshGit: () => set((state) => ({ gitRefreshToken: state.gitRefreshToken + 1 })),
}));
