import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Editor, { loader, type OnMount } from "@monaco-editor/react";
import EditorWorker from "monaco-editor/esm/vs/editor/editor.worker?worker";
import JsonWorker from "monaco-editor/esm/vs/language/json/json.worker?worker";
import CssWorker from "monaco-editor/esm/vs/language/css/css.worker?worker";
import HtmlWorker from "monaco-editor/esm/vs/language/html/html.worker?worker";
import TsWorker from "monaco-editor/esm/vs/language/typescript/ts.worker?worker";
import {
  Bot, ChevronDown, ChevronRight, Ellipsis, FileCode2, FileText, Files, Folder,
  FilePlus2, FolderOpen, FolderPlus, GitBranch, MessageSquare, PanelRight, Play, RefreshCw,
  PanelBottom, PanelLeft, Save, Search, Send, Settings, ShieldCheck, SquareTerminal, X, Columns2, Rows2, Pin, RotateCcw, CircleAlert,
  UserCircle, Github, Puzzle, Activity, Coins, Wrench,
} from "lucide-react";
import { api, checkModelHealth, getCachedSessionToken, websocketProtocols, type ModelHealth } from "./services/api";
import { ACTIVE_WORKSPACE_STORAGE_KEY, useMantisStore, type OpenTab } from "./stores/useMantisStore";
import { UnifiedAssistantPanel } from "./components/UnifiedAssistantPanel";
import { TerminalTabsPanel } from "./components/TerminalTabsPanel";
import { SourceControlPanel } from "./components/SourceControlPanel";
import { ProductivityPanel } from "./components/ProductivityPanel";
import { ExtensionsPanel } from "./components/ExtensionsPanel";
import { AgentInsightsPanel } from "./components/AgentInsightsPanel";
import { UsageDashboardPanel } from "./components/UsageDashboardPanel";
import { DeveloperToolsPanel } from "./components/DeveloperToolsPanel";
import type { EditorProblem, GitStatus, SearchResult, View, WorkspaceFile } from "./types/models";
import { fileLanguage } from "./utils/fileLanguage";
import { rankFuzzy } from "./utils/fuzzy";
import { findKeybinding, type Keybinding } from "./utils/keybindings";
import { registerMantisMonacoTheme } from "./theme/monaco";
import { getActiveEditor, setActiveEditor } from "./utils/editorManager";
import { LspClient, diagnosticsToMarkers, toFileUri } from "./services/lsp";
import { AGENT_NAME, APP_NAME } from "./brand";

loader.config({
  paths: {
    vs: import.meta.env.DEV ? "/node_modules/monaco-editor/min/vs" : "./monaco/vs",
  },
});

const inlineCompletionCache = new Map<string, { text: string; expiresAt: number }>();

window.MonacoEnvironment = {
  getWorker(_: unknown, label: string) {
    if (label === "json") return new JsonWorker();
    if (label === "css" || label === "scss" || label === "less") return new CssWorker();
    if (label === "html" || label === "handlebars" || label === "razor") return new HtmlWorker();
    if (label === "typescript" || label === "javascript") return new TsWorker();
    return new EditorWorker();
  },
};

void import("monaco-editor").then((monaco) => {
  monaco.languages.typescript.javascriptDefaults.setCompilerOptions({ allowNonTsExtensions: true, jsx: monaco.languages.typescript.JsxEmit.ReactJSX, module: monaco.languages.typescript.ModuleKind.ESNext, target: monaco.languages.typescript.ScriptTarget.ES2020 });
  monaco.languages.typescript.typescriptDefaults.setCompilerOptions({ allowNonTsExtensions: true, jsx: monaco.languages.typescript.JsxEmit.ReactJSX, module: monaco.languages.typescript.ModuleKind.ESNext, target: monaco.languages.typescript.ScriptTarget.ES2020 });
});

function MantisMark({ compact = false }: { compact?: boolean }) {
  return <div className={compact ? "mantis-mark compact" : "mantis-mark"} aria-label={APP_NAME}><svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4c-4.2 0-7.5 2.8-7.5 6.5 0 2.2 1.1 3.9 2.8 5.1-2.2.5-4.1 1.8-5.6 3.6l2.1 1.7c1.5-1.7 3.3-2.5 5.4-2.6v5.5h2v-5.5h1.6v5.5h2v-5.5c2.1.1 3.9.9 5.4 2.6l2.1-1.7c-1.5-1.8-3.4-3.1-5.6-3.6 1.7-1.2 2.8-2.9 2.8-5.1C23.5 6.8 20.2 4 16 4Zm-4.4 6.2c.8-1.6 2.4-2.4 4.4-2.4s3.6.8 4.4 2.4c-.8 1-2.3 1.7-4.4 1.7s-3.6-.7-4.4-1.7Z" /></svg>{!compact && <span>{APP_NAME}</span>}</div>;
}

function FileMenu({ onOpenWorkspace, onNewFile, onNewTextFile, onNewWindow = () => undefined, onOpenRecent = () => undefined, recentWorkspaces = [], onCloseWorkspace, canClose }: { onOpenWorkspace: () => void; onNewFile: () => void; onNewTextFile: () => void; onNewWindow?: () => void; onOpenRecent?: (path: string) => void; recentWorkspaces?: string[]; onCloseWorkspace: () => void; canClose: boolean }) {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (event: MouseEvent) => { if (menuRef.current && !menuRef.current.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  const action = (handler: () => void) => { setOpen(false); handler(); };
  return <div className="title-menus"><div className="file-menu" ref={menuRef}>
    <button className="file-menu-trigger" onClick={() => setOpen((value) => !value)} aria-expanded={open}>File</button>
    {open && <div className="file-menu-popover" role="menu">
      <button className="file-menu-item" onClick={() => action(onNewTextFile)}><FileText size={15} /><span>New Text File</span><kbd>Ctrl+N</kbd></button>
      <button className="file-menu-item" onClick={() => action(onNewFile)}><FilePlus2 size={15} /><span>New File...</span><kbd>Ctrl+Alt+N</kbd></button>
      <button className="file-menu-item" onClick={() => action(onNewWindow)}><Files size={15} /><span>New Window</span><kbd>Ctrl+Shift+N</kbd></button>
      <div className="file-menu-divider" />
      <button className="file-menu-item" onClick={() => action(onOpenWorkspace)}><FolderOpen size={15} /><span>{canClose ? "Add Folder to Workspace..." : "Open Folder..."}</span><kbd>Ctrl+K Ctrl+O</kbd></button>
      <button className="file-menu-item disabled" disabled><FolderOpen size={15} /><span>Open Workspace from File...</span></button>
      {recentWorkspaces.length ? recentWorkspaces.slice(0, 5).map((path) => <button className="file-menu-item" key={path} onClick={() => action(() => onOpenRecent(path))}><FolderOpen size={15} /><span title={path}>{path.split("\\").pop() || path}</span></button>) : <button className="file-menu-item disabled" disabled><RefreshCw size={15} /><span>Open Recent</span><ChevronRight size={14} /></button>}
      <div className="file-menu-divider" />
      <button className="file-menu-item" onClick={() => action(onCloseWorkspace)} disabled={!canClose}><X size={15} /><span>Close Folder</span></button>
    </div>}
  </div><HeaderMenu label="Edit" items={[{ label: "Undo", shortcut: "Ctrl+Z" }, { label: "Redo", shortcut: "Ctrl+Y" }, { label: "Find", shortcut: "Ctrl+F" }]} /><HeaderMenu label="View" items={[{ label: "Command Palette", shortcut: "Ctrl+Shift+P", action: () => window.dispatchEvent(new Event("mantis:open-command-palette")) }, { label: "Toggle Sidebar", shortcut: "Ctrl+B", action: () => window.dispatchEvent(new Event("mantis:toggle-sidebar")) }, { label: "Toggle Chat", shortcut: "Ctrl+Alt+B", action: () => window.dispatchEvent(new Event("mantis:toggle-assistant")) }]} /></div>;
}

function HeaderMenu({ label, items }: { label: string; items: Array<{ label: string; shortcut?: string; action?: () => void; disabled?: boolean }> }) {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (event: MouseEvent) => { if (menuRef.current && !menuRef.current.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  return <div className="file-menu" ref={menuRef}><button className="file-menu-trigger" onClick={() => setOpen((value) => !value)} aria-expanded={open}>{label}</button>{open && <div className="file-menu-popover" role="menu">{items.map((item) => <button className="file-menu-item" key={item.label} disabled={item.disabled} onClick={() => { setOpen(false); item.action?.(); }}><span /><span>{item.label}</span>{item.shortcut && <kbd>{item.shortcut}</kbd>}</button>)}</div>}</div>;
}

function ActivityBar({ view, setView, onRun, onStop, canRun = false, isRunning = false, onMore = () => window.dispatchEvent(new Event("mantis:open-command-palette")), onSettings = () => setView("settings") }: { view: View; setView: (view: View) => void; onRun?: () => void; onStop?: () => void; canRun?: boolean; isRunning?: boolean; onMore?: () => void; onSettings?: () => void; assistantOpen?: boolean; setAssistantOpen?: (open: boolean) => void }) {
  const button = (label: string, icon: ReactNode, active: boolean, action: () => void, disabled = false) => <button className={`activity-button ${active ? "active" : ""}`} onClick={action} title={disabled ? `${label} — unavailable` : label} disabled={disabled}>{icon}</button>;
  return <aside className="activity-bar"><MantisMark compact /><div className="activity-group">{button("Explorer", <Files size={16} />, view === "explorer", () => setView("explorer"))}{button("Search", <Search size={16} />, view === "search", () => setView("search"))}{button("Source Control and GitHub", <Github size={16} />, view === "source-control" || view === "github", () => setView("source-control"))}{button("Extensions", <Puzzle size={16} />, view === "extensions", () => setView("extensions"))}{button("Developer Tools", <Wrench size={16} />, view === "developer-tools", () => setView("developer-tools"))}{button("Agent insights", <Activity size={16} />, view === "agent-insights", () => setView("agent-insights"))}{button("AI Usage", <Coins size={16} />, view === "ai-usage", () => setView("ai-usage"))}{button(isRunning ? "Stop running code" : "Run active Python or JavaScript file", isRunning ? <SquareTerminal size={16} /> : <Play size={16} />, false, () => isRunning ? onStop?.() : onRun?.(), isRunning ? !onStop : !canRun || !onRun)}{button("Problems", <CircleAlert size={16} />, view === "problems", () => setView("problems"))}{button("More views", <Ellipsis size={16} />, false, onMore)}</div><div className="activity-bottom">{button("Settings", <Settings size={16} />, view === "settings", onSettings)}{button("Account", <UserCircle size={16} />, false, () => undefined, true)}</div></aside>;
}

function FileIcon({ path }: { path: string }) {
  const extension = path.split(".").pop()?.toLowerCase() ?? "file";
  const codeFile = ["py", "js", "jsx", "ts", "tsx", "css", "scss", "html", "xml", "sql", "json", "yaml", "yml", "java", "kt", "cpp", "cc", "c", "h", "hpp", "ps1"].includes(extension);
  return <span className={`file-icon file-icon-${extension}`} title={`.${extension} file`}>{codeFile ? <FileCode2 size={14} /> : <FileText size={14} />}</span>;
}

type FileTreeNode = { name: string; path: string; kind: "file" | "directory"; children: FileTreeNode[] };
type WorkspaceFolderEntry = { path: string; name: string };
const WORKSPACE_FOLDERS_STORAGE_KEY = "mantis-workspace-folders";

function readWorkspaceFolders(): WorkspaceFolderEntry[] {
  try {
    const saved = JSON.parse(localStorage.getItem(WORKSPACE_FOLDERS_STORAGE_KEY) ?? "null") as WorkspaceFolderEntry[] | null;
    if (Array.isArray(saved)) return saved.filter((item) => item && typeof item.path === "string" && typeof item.name === "string");
    const active = JSON.parse(localStorage.getItem(ACTIVE_WORKSPACE_STORAGE_KEY) ?? "null") as { workspace_path?: string; workspace_name?: string } | null;
    return active?.workspace_path ? [{ path: active.workspace_path, name: active.workspace_name || active.workspace_path.split(/[\\/]/).pop() || active.workspace_path }] : [];
  } catch { return []; }
}

function sameWorkspacePath(left: string, right: string): boolean {
  return left.replace(/[\\/]+$/, "").replace(/\\/g, "/").toLowerCase() === right.replace(/[\\/]+$/, "").replace(/\\/g, "/").toLowerCase();
}

function buildFileTree(files: WorkspaceFile[]): FileTreeNode[] {
  const roots: FileTreeNode[] = [];
  for (const file of files) {
    let current = roots;
    const parts = file.path.split("/");
    parts.forEach((name, index) => {
      const path = parts.slice(0, index + 1).join("/");
      const kind = index === parts.length - 1 ? file.kind : "directory";
      let node = current.find((item) => item.name === name);
      if (!node) {
        node = { name, path, kind, children: [] };
        current.push(node);
      }
      if (kind === "directory") current = node.children;
    });
  }
  const sort = (nodes: FileTreeNode[]) => { nodes.sort((a, b) => Number(b.kind === "directory") - Number(a.kind === "directory") || a.name.localeCompare(b.name)); nodes.forEach((node) => sort(node.children)); };
  sort(roots);
  return roots;
}

function ExplorerPanel({ onOpen, onWorkspace, onNewFile, onRename, onDelete, workspaceFolders = [], workspacePath = null }: { onOpen: (path: string) => void; onWorkspace: (path?: string) => void; onNewFile: () => void; onRename: (source: string, destination: string) => void; onDelete: (path: string) => void; workspaceFolders?: WorkspaceFolderEntry[]; workspacePath?: string | null }) {
  const { workspaceName, files, workspaceId, setFiles, activePath, showExcluded } = useMantisStore();
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const tree = useMemo(() => buildFileTree(files), [files]);
  const refresh = async () => { if (workspaceId) setFiles(await api.listFiles(workspaceId, showExcluded)); };
  useEffect(() => {
    if (!activePath) return;
    const parts = activePath.split("/");
    const parents: Record<string, boolean> = {};
    for (let index = 1; index < parts.length; index += 1) parents[parts.slice(0, index).join("/")] = true;
    if (Object.keys(parents).length) setExpanded((state) => ({ ...state, ...parents }));
  }, [activePath]);
  const createFolder = async () => { if (!workspaceId) return; const path = window.prompt("New folder path", "src"); if (!path?.trim()) return; try { await api.createFolder(workspaceId, path.trim()); await refresh(); } catch (reason) { window.alert(reason instanceof Error ? reason.message : "Could not create folder"); } };
  const managePath = async (node: FileTreeNode) => {
    if (!workspaceId) return;
    const action = window.prompt(`${node.path}\nType rename or delete`, "rename")?.trim().toLowerCase();
    try {
      if (action === "rename") {
        const name = window.prompt("New name", node.name)?.trim();
        if (!name) return;
        const parent = node.path.includes("/") ? `${node.path.slice(0, node.path.lastIndexOf("/"))}/` : "";
        const destination = `${parent}${name}`;
        await api.renamePath(workspaceId, node.path, destination);
        onRename(node.path, destination);
      } else if (action === "delete" && window.confirm(`Delete ${node.path}?`)) {
        await api.deletePath(workspaceId, node.path);
        onDelete(node.path);
      } else return;
      await refresh();
    } catch (reason) { window.alert(reason instanceof Error ? reason.message : "File operation failed"); }
  };
  const renderNode = (node: FileTreeNode, depth: number): ReactNode => {
    const isExpanded = expanded[node.path] ?? false;
    if (node.kind === "directory") return <div key={node.path}><button className="tree-row folder-row" style={{ paddingLeft: 10 + depth * 16 }} onClick={() => setExpanded((state) => ({ ...state, [node.path]: !isExpanded }))} onContextMenu={(event) => { event.preventDefault(); void managePath(node); }}><span>{isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span><Folder size={15} className="folder-icon" /><span>{node.name}</span></button>{isExpanded && node.children.map((child) => renderNode(child, depth + 1))}</div>;
    return <button key={node.path} className={`tree-row file-row ${node.path === activePath ? "active" : ""}`} style={{ paddingLeft: 26 + depth * 16 }} onClick={() => onOpen(node.path)} onContextMenu={(event) => { event.preventDefault(); void managePath(node); }} title={node.path}><FileIcon path={node.path} /><span>{node.name}</span></button>;
  };
  const recent = (() => { try { return JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[]; } catch { return []; } })();
  return <section className="side-panel explorer-panel"><div className="panel-heading"><span>Explorer</span>{workspaceId && <div className="panel-actions"><button onClick={() => onWorkspace()} title="Add Folder to Workspace"><FolderOpen size={15} /></button><button onClick={onNewFile} title="New file"><FilePlus2 size={15} /></button><button onClick={() => void createFolder()} title="New folder"><FolderPlus size={15} /></button><button onClick={() => void refresh()} title="Refresh explorer"><RefreshCw size={15} /></button></div>}</div>{!workspaceId ? <div className="empty-panel"><Folder size={24} /><span>Open a folder to begin.</span><button className="primary-action" onClick={() => onWorkspace()}>Open Folder</button>{recent.length > 0 && <div className="recent-list"><strong>Recent</strong>{recent.slice(0, 5).map((path) => <button key={path} onClick={() => onWorkspace(path)} title={path}>{path.split("\\").pop() || path}</button>)}</div>}</div> : <div className="workspace-roots">{(workspaceFolders.length ? workspaceFolders : [{ path: "", name: workspaceName ?? "Workspace" }]).map((root) => { const active = !root.path || !workspacePath || sameWorkspacePath(root.path, workspacePath); return <div className="workspace-root" key={root.path || root.name}><button className={`workspace-picker ${active ? "active" : ""}`} onClick={() => root.path && !active ? onWorkspace(root.path) : undefined} aria-expanded={active}><FolderOpen size={15} /><span>{root.name}</span>{active && <ChevronDown size={14} />}</button>{active && <div className="file-tree">{tree.map((node) => renderNode(node, 0))}</div>}</div>; })}</div>}</section>;
}

function QuickOpen({ onOpen, onClose }: { onOpen: (path: string) => void; onClose: () => void }) {
  const { files, tabs } = useMantisStore();
  const [query, setQuery] = useState("");
  const candidates = useMemo(() => {
    const paths = files.filter((file) => file.kind === "file").map((file) => file.path);
    const recent = tabs.map((tab) => tab.path);
    return [...new Set([...recent, ...paths])];
  }, [files, tabs]);
  const results = useMemo(() => rankFuzzy(candidates, query.replace(/^[:@]/, ""), (path) => path).slice(0, 50), [candidates, query]);
  const submit = () => {
    if (query.startsWith(":")) {
      const line = Number.parseInt(query.slice(1), 10);
      if (Number.isFinite(line)) getActiveEditor()?.setPosition({ lineNumber: Math.max(1, line), column: 1 });
      onClose();
      return;
    }
    if (query.startsWith("@")) {
      getActiveEditor()?.trigger("mantis", "editor.action.quickOutline", null);
      onClose();
      return;
    }
    if (results[0]) { onOpen(results[0]); onClose(); }
  };
  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.currentTarget === event.target) onClose(); }}><section className="quick-open-modal" role="dialog" aria-label="Quick Open"><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") submit(); if (event.key === "Escape") onClose(); }} placeholder="Search files, :line, or @symbol" /><div className="quick-open-results">{query.startsWith(":") ? <div className="palette-hint">Go to line {query.slice(1) || "…"}</div> : query.startsWith("@") ? <div className="palette-hint">Press Enter to open the current file symbol outline</div> : results.map((path) => <button key={path} onClick={() => { onOpen(path); onClose(); }}>{path}</button>)}</div></section></div>;
}

function CommandPalette({ commands, onClose }: { commands: Keybinding[]; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const results = useMemo(() => rankFuzzy(commands, query, (command) => `${command.label} ${command.id}`), [commands, query]);
  const submit = () => { const command = results[0]; if (command) { command.run(); onClose(); } };
  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.currentTarget === event.target) onClose(); }}><section className="quick-open-modal command-palette" role="dialog" aria-label="Command Palette"><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") submit(); if (event.key === "Escape") onClose(); }} placeholder="Type a command" /><div className="quick-open-results">{results.map((command) => <button key={command.id} onClick={() => { command.run(); onClose(); }}><span>{command.label}</span><kbd>{command.shortcut}</kbd></button>)}</div></section></div>;
}

function SearchPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const workspaceId = useMantisStore((state) => state.workspaceId); const refreshGit = useMantisStore((state) => state.refreshGit); const [query, setQuery] = useState(""); const [replacement, setReplacement] = useState(""); const [results, setResults] = useState<SearchResult[]>([]); const [error, setError] = useState(""); const [useRegex, setUseRegex] = useState(false); const [caseSensitive, setCaseSensitive] = useState(false); const [wholeWord, setWholeWord] = useState(false); const [include, setInclude] = useState(""); const [exclude, setExclude] = useState("node_modules/**,.git/**"); const [replaceStatus, setReplaceStatus] = useState("");
  const options = { useRegex, caseSensitive, wholeWord, includeGlobs: include.split(",").map((item) => item.trim()).filter(Boolean), excludeGlobs: exclude.split(",").map((item) => item.trim()).filter(Boolean) };
  const search = async () => { if (!workspaceId || !query.trim()) return; try { setError(""); setReplaceStatus(""); setResults(await api.search(workspaceId, query.trim(), options)); } catch (reason) { setError(reason instanceof Error ? reason.message : "Search failed"); } };
  const replaceAll = async () => { if (!workspaceId || !query.trim() || !window.confirm("Apply this replacement to all matching files? A checkpoint will be created.")) return; try { setError(""); const result = await api.replaceSearch(workspaceId, { query: query.trim(), replacement, ...options }); setReplaceStatus(`${result.total_replacements} replacement(s) applied; checkpoint ${result.checkpoint_id ?? "not needed"}.`); refreshGit(); } catch (reason) { setError(reason instanceof Error ? reason.message : "Replace failed"); } };
  return <section className="side-panel"><div className="panel-heading"><span>Search</span></div><div className="search-box"><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === "Enter" && void search()} placeholder="Search workspace" /><Search size={15} /></div><div className="search-options"><label><input type="checkbox" checked={useRegex} onChange={(event) => setUseRegex(event.target.checked)} />Regex</label><label><input type="checkbox" checked={caseSensitive} onChange={(event) => setCaseSensitive(event.target.checked)} />Case</label><label><input type="checkbox" checked={wholeWord} onChange={(event) => setWholeWord(event.target.checked)} />Word</label><input value={include} onChange={(event) => setInclude(event.target.value)} placeholder="Include globs" /><input value={exclude} onChange={(event) => setExclude(event.target.value)} placeholder="Exclude globs" /></div><div className="replace-box"><input value={replacement} onChange={(event) => setReplacement(event.target.value)} placeholder="Replace with" /><button onClick={() => void replaceAll()} disabled={!query.trim() || !workspaceId}>Replace all</button></div>{error && <p className="error-text">{error}</p>}{replaceStatus && <p className="settings-result">{replaceStatus}</p>}<div className="search-results">{results.map((result) => <button key={`${result.path}:${result.line}`} onClick={() => onOpen(result.path)}><span>{result.path}:{result.line}</span><small>{result.preview}</small></button>)}</div></section>;
}

function LegacyGitPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const { workspaceId, gitRefreshToken } = useMantisStore();
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [diff, setDiff] = useState("");
  const [error, setError] = useState("");
  const refresh = async () => { if (!workspaceId) return; try { setError(""); setStatus(await api.gitStatus(workspaceId)); setDiff((await api.gitDiff(workspaceId)).diff); } catch (reason) { setError(reason instanceof Error ? reason.message : "Git status failed"); } };
  useEffect(() => { void refresh(); }, [workspaceId, gitRefreshToken]);
  const stage = async (path: string) => { if (!workspaceId) return; await api.gitStage(workspaceId, [path]); await refresh(); };
  const unstage = async (path: string) => { if (!workspaceId) return; await api.gitUnstage(workspaceId, [path]); await refresh(); };
  return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div>{error ? <p className="error-text">{error}</p> : !workspaceId ? <div className="empty-panel"><GitBranch size={24} /><span>Open a workspace to inspect Git.</span></div> : !status?.is_repository ? <div className="empty-panel"><GitBranch size={24} /><span>This workspace is not a Git repository.</span></div> : <><div className="git-branch"><GitBranch size={14} />{status.branch ?? "HEAD"}</div><div className="git-file-list">{status.files.length ? status.files.map((file) => <div className="git-file-row" key={file.path}><button onClick={() => onOpen(file.path)} title="Open file"><span className="git-badge">{file.index !== " " ? file.index : file.worktree}</span>{file.path}</button><span className="git-actions">{file.index === " " && file.worktree !== " " ? <button onClick={() => void stage(file.path)} title="Stage file">+</button> : <button onClick={() => void unstage(file.path)} title="Unstage file">−</button>}</span></div>) : <div className="empty-panel"><span>Working tree clean.</span></div>}</div><pre className="git-diff">{diff || "No unstaged diff."}</pre></>}</section>;
}

function ProblemsPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const problems = useMantisStore((state) => state.problems);
  const label = (severity: EditorProblem["severity"]) => severity === 1 ? "Error" : severity === 2 ? "Warning" : severity === 3 ? "Info" : "Hint";
  return <section className="side-panel problems-panel"><div className="panel-heading"><span>Problems</span><span>{problems.length}</span></div>{problems.length === 0 ? <div className="empty-panel"><CircleAlert size={24} /><span>No problems detected.</span></div> : <div className="problem-list">{problems.map((problem, index) => <button className="problem-row" key={`${problem.path}:${problem.line}:${problem.column}:${index}`} onClick={() => onOpen(problem.path)}><span className={`problem-severity severity-${problem.severity}`}>{label(problem.severity)}</span><strong>{problem.message}</strong><small>{problem.path}:{problem.line}:{problem.column}{problem.source ? ` · ${problem.source}` : ""}</small></button>)}</div>}</section>;
}

function ManagedEditor({ tab, options, onChange, onSelection }: { tab: OpenTab; options: Record<string, unknown>; onChange: (value: string) => void; onSelection: (value: string) => void }) {
  const editorRef = useRef<Parameters<OnMount>[0] | null>(null);
  const selectionRef = useRef<{ dispose: () => void } | null>(null);
  const completionRef = useRef<{ dispose: () => void } | null>(null);
  const workspaceId = useMantisStore((state) => state.workspaceId);
  useEffect(() => () => {
    selectionRef.current?.dispose();
    selectionRef.current = null;
    completionRef.current?.dispose();
    completionRef.current = null;
    if (getActiveEditor() === editorRef.current) setActiveEditor(null);
    editorRef.current = null;
  }, []);
  const mount: OnMount = (editor, monaco) => {
    editorRef.current = editor;
    setActiveEditor(editor);
    selectionRef.current?.dispose();
    completionRef.current?.dispose();
    completionRef.current = null;
    if (workspaceId && tab.kind === "text") {
      completionRef.current = monaco.languages.registerInlineCompletionsProvider(tab.language, {
        provideInlineCompletions: async (model, position, _context, token) => {
          if (token.isCancellationRequested) return { items: [] };
          const prefix = model.getValueInRange({ startLineNumber: 1, startColumn: 1, endLineNumber: position.lineNumber, endColumn: position.column });
          const lastLine = model.getLineCount();
          const suffix = model.getValueInRange({ startLineNumber: position.lineNumber, startColumn: position.column, endLineNumber: lastLine, endColumn: model.getLineMaxColumn(lastLine) });
          if (prefix.trim().length < 2 || prefix.length > 12_000) return { items: [] };
          await new Promise((resolve) => window.setTimeout(resolve, 400));
          if (token.isCancellationRequested) return { items: [] };
          const cacheKey = `${workspaceId}\n${tab.path}\n${prefix}\n${suffix}`;
          const cached = inlineCompletionCache.get(cacheKey);
          if (cached && cached.expiresAt > Date.now()) return { items: cached.text ? [{ insertText: cached.text, range: new monaco.Range(position.lineNumber, position.column, position.lineNumber, position.column) }] : [] };
          const controller = new AbortController();
          const cancellation = token.onCancellationRequested(() => controller.abort());
          try {
            const result = await api.inlineCompletion({ workspace_id: workspaceId, path: tab.path, prefix, suffix, language: tab.language }, controller.signal);
            if (token.isCancellationRequested || !result.text) return { items: [] };
            inlineCompletionCache.set(cacheKey, { text: result.text, expiresAt: Date.now() + 30_000 });
            while (inlineCompletionCache.size > 100) inlineCompletionCache.delete(inlineCompletionCache.keys().next().value!);
            return { items: [{ insertText: result.text, range: new monaco.Range(position.lineNumber, position.column, position.lineNumber, position.column) }] };
          } catch { return { items: [] }; }
          finally { cancellation.dispose(); }
        },
        freeInlineCompletions: () => undefined,
      });
    }
    selectionRef.current = editor.onDidChangeCursorSelection((event) => {
      const model = editor.getModel();
      onSelection(model ? model.getValueInRange(event.selection) : "");
    });
    const navigationActions = [
      { id: "mantis.goToDefinition", label: "Go to Definition", method: "textDocument/definition", key: monaco.KeyMod.Alt | monaco.KeyCode.F12 },
      { id: "mantis.goToDeclaration", label: "Go to Declaration", method: "textDocument/declaration", key: monaco.KeyMod.CtrlCmd | monaco.KeyCode.F12 },
      { id: "mantis.goToImplementation", label: "Go to Implementation", method: "textDocument/implementation", key: monaco.KeyMod.CtrlCmd | monaco.KeyMod.Shift | monaco.KeyCode.F12 },
      { id: "mantis.findReferences", label: "Find References", method: "textDocument/references", key: monaco.KeyMod.Shift | monaco.KeyCode.F12 },
    ];
    for (const action of navigationActions) editor.addAction({ id: action.id, label: action.label, keybindings: [action.key], run: (activeEditor) => {
      const position = activeEditor.getPosition();
      if (position) window.dispatchEvent(new CustomEvent("mantis:lsp-request", { detail: { path: tab.path, method: action.method, position: { line: position.lineNumber - 1, character: position.column - 1 } } }));
    } });
    editor.addAction({ id: "mantis.workspaceSymbolSearch", label: "Workspace Symbol Search", keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyT], run: () => {
      const query = window.prompt("Search workspace symbols");
      if (query?.trim()) window.dispatchEvent(new CustomEvent("mantis:lsp-request", { detail: { path: tab.path, method: "workspace/symbol", query: query.trim() } }));
    } });
  };
  return <Editor key={tab.path} height="100%" theme="mantis-white" beforeMount={registerMantisMonacoTheme} path={tab.path} language={tab.language} value={tab.content} onChange={(value) => onChange(value ?? "")} onMount={mount} options={options} />;
}

function EditorArea({ onSave, onSaveAll = async () => undefined, onRun, onStop = () => undefined, onCloseTab = (path) => useMantisStore.getState().closeTab(path), isRunning, onOpenWorkspace = () => window.dispatchEvent(new Event("mantis:open-folder")), recentWorkspaces = [] }: { onSave: () => Promise<void>; onSaveAll?: () => Promise<void>; onRun: () => void | Promise<void>; onStop?: () => void; onCloseTab?: (path: string) => void; isRunning: boolean; onOpenWorkspace?: () => void; recentWorkspaces?: string[] }) {
  const { tabs, activePath, secondaryActivePath, splitDirection, updateTab, setSelection, setSecondaryActivePath, setSplitDirection, editorFontSize, editorFontFamily, tabSize, insertSpaces, minimap, wordWrap, renderWhitespace, bracketPairColorization, indentGuides, stickyScroll } = useMantisStore();
  const [contextMenu, setContextMenu] = useState<{ path: string; x: number; y: number } | null>(null);
  const [lspStatus, setLspStatus] = useState("");
  const [navigationResults, setNavigationResults] = useState<Array<{ path: string; line: number; name?: string }>>([]);
  const lspRef = useRef<LspClient | null>(null);
  const dragPath = useRef<string | null>(null);
  const active = tabs.find((tab) => tab.path === activePath);
  const basenameCounts = tabs.reduce<Record<string, number>>((counts, tab) => { const name = tab.path.split("/").pop() ?? tab.path; counts[name] = (counts[name] ?? 0) + 1; return counts; }, {});
  const tabLabel = (path: string) => { const name = path.split("/").pop() ?? path; if ((basenameCounts[name] ?? 0) < 2) return name; const parts = path.split("/"); return `${parts.at(-2) ?? ""}/${name}`; };
  const editorOptions = { minimap: { enabled: minimap }, fontSize: editorFontSize, fontFamily: editorFontFamily, tabSize, insertSpaces, padding: { top: 16 }, smoothScrolling: true, automaticLayout: true, wordWrap, renderWhitespace, bracketPairColorization: { enabled: bracketPairColorization }, guides: { indentation: indentGuides }, stickyScroll: { enabled: stickyScroll }, lineNumbers: "on" as const, renderLineHighlight: "line" as const };
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const workspacePath = useMantisStore((state) => state.workspacePath);
  const setProblemsForFile = useMantisStore((state) => state.setProblemsForFile);
  const activeLanguage = active?.language ?? "";
  const renderPane = (path: string | null) => {
    const tab = tabs.find((item) => item.path === path);
    if (!tab) return <Welcome onOpenWorkspace={onOpenWorkspace} recentWorkspaces={recentWorkspaces} />;
    if (tab.kind === "image" && tab.previewUrl) return <div className="file-preview image-preview"><img src={tab.previewUrl} alt={tab.path} /></div>;
    if (tab.kind === "binary") return <div className="file-preview binary-preview"><FileText size={30} /><strong>{tab.path}</strong><p>{tab.previewMessage ?? "This binary file cannot be rendered in the editor."}</p></div>;
    return <ManagedEditor tab={tab} onChange={(value) => updateTab(tab.path, value)} onSelection={setSelection} options={{ ...editorOptions, scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8, useShadows: false, verticalHasArrows: false, horizontalHasArrows: false } }} />;
  };
  useEffect(() => {
    const navigate = async (event: Event) => {
      const detail = (event as CustomEvent<{ path: string; method: string; position?: { line: number; character: number }; query?: string }>).detail;
      const client = lspRef.current;
      if (!client || detail.path !== activePath || !workspacePath) { setLspStatus("Open a supported source file and wait for its language server before navigating."); return; }
      try {
        const params = detail.method === "workspace/symbol" ? { query: detail.query ?? "" } : { textDocument: { uri: toFileUri(workspacePath, detail.path) }, position: detail.position, context: { includeDeclaration: true } };
        const result = await client.request(detail.method, params);
        const locations = Array.isArray(result) ? result : result ? [result] : [];
        const navTargets = locations.flatMap((value) => {
          const item = value as { name?: string; uri?: string; targetUri?: string; range?: { start?: { line?: number; character?: number } }; targetSelectionRange?: { start?: { line?: number; character?: number } }; location?: { uri?: string; range?: { start?: { line?: number; character?: number } } } };
          const targetUri = item.uri ?? item.targetUri ?? item.location?.uri;
          if (!targetUri) return [];
          const targetPath = decodeURIComponent(new URL(targetUri).pathname).replace(/^\/?[A-Za-z]:/, (drive) => drive.replace(/^\//, "")).replace(/\\/g, "/");
          const workspaceRoot = workspacePath.replace(/\\/g, "/").replace(/\/$/, "");
          const relativePath = targetPath.startsWith(`${workspaceRoot}/`) ? targetPath.slice(workspaceRoot.length + 1) : "";
          const targetRange = item.targetSelectionRange ?? item.range ?? item.location?.range;
          return relativePath ? [{ path: relativePath, line: (targetRange?.start?.line ?? 0) + 1, name: item.name }] : [];
        });
        setNavigationResults(navTargets);
        const location = locations[0] as { uri?: string; targetUri?: string; range?: { start?: { line?: number; character?: number } }; targetSelectionRange?: { start?: { line?: number; character?: number } }; location?: { uri?: string; range?: { start?: { line?: number; character?: number } } } } | undefined;
        const uri = location?.uri ?? location?.targetUri ?? location?.location?.uri;
        if (uri && detail.method !== "textDocument/references" && detail.method !== "workspace/symbol") {
          const url = new URL(uri);
          let path = decodeURIComponent(url.pathname);
          if (/^\/[A-Za-z]:\//.test(path)) path = path.slice(1);
          path = path.replace(/\\/g, "/");
          const root = workspacePath.replace(/\\/g, "/").replace(/\/$/, "");
          const relative = path.startsWith(`${root}/`) ? path.slice(root.length + 1) : "";
          const range = location?.targetSelectionRange ?? location?.range ?? location?.location?.range;
          if (relative) window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: relative, line: (range?.start?.line ?? 0) + 1, column: (range?.start?.character ?? 0) + 1 } }));
        }
        if (!locations.length) setLspStatus("No matching language-server result.");
      } catch (error) { setLspStatus(error instanceof Error ? error.message : "Code navigation failed."); }
    };
    window.addEventListener("mantis:lsp-request", navigate);
    return () => window.removeEventListener("mantis:lsp-request", navigate);
  }, [activePath, workspacePath]);
  useEffect(() => {
    lspRef.current?.close();
    lspRef.current = null;
    setLspStatus("");
    const supported = new Set(["python", "javascript", "typescript", "json", "css", "html"]);
    const tab = tabs.find((item) => item.path === activePath);
    const editor = getActiveEditor();
    if (!workspaceId || !workspacePath || !tab || !editor || !supported.has(tab.language)) return;
    const client = new LspClient(workspaceId, tab.language, workspacePath, tab.path, (_path, diagnostics) => {
      const model = editor.getModel();
      if (!model) return;
      void import("monaco-editor").then((monaco) => {
        const markers = diagnosticsToMarkers(diagnostics).map((marker) => ({ ...marker, severity: marker.severity === 1 ? monaco.MarkerSeverity.Error : marker.severity === 2 ? monaco.MarkerSeverity.Warning : marker.severity === 3 ? monaco.MarkerSeverity.Info : monaco.MarkerSeverity.Hint }));
        monaco.editor.setModelMarkers(model, "mantis-lsp", markers);
      });
      setProblemsForFile(tab.path, diagnostics.map((diagnostic) => ({ path: tab.path, line: diagnostic.range.start.line + 1, column: diagnostic.range.start.character + 1, message: diagnostic.message, severity: diagnostic.severity ?? 1, source: diagnostic.source })));
    }, (message) => setLspStatus(message));
    lspRef.current = client;
    void client.connect(tab.content);
    const subscription = editor.onDidChangeModelContent(() => client.update(editor.getValue()));
    return () => { subscription.dispose(); client.close(); if (lspRef.current === client) lspRef.current = null; };
  }, [activePath, activeLanguage, workspaceId, workspacePath, setProblemsForFile]);
  return <section className="editor-area" onClick={() => setContextMenu(null)}><div className="tabs-bar">{tabs.map((tab) => <div key={tab.path} className={`editor-tab ${tab.path === activePath ? "active" : ""} ${tab.pinned ? "pinned" : ""}`} draggable={!tab.pinned} onDragStart={() => { dragPath.current = tab.path; }} onDragOver={(event) => event.preventDefault()} onDrop={() => { if (dragPath.current) useMantisStore.getState().reorderTabs(dragPath.current, tab.path); dragPath.current = null; }} onContextMenu={(event) => { event.preventDefault(); setContextMenu({ path: tab.path, x: event.clientX, y: event.clientY }); }}><button title={tab.path} onMouseDown={(event) => { if (event.button === 1) { event.preventDefault(); onCloseTab(tab.path); } }} onClick={() => useMantisStore.getState().focusTab(tab.path)}>{tab.pinned && <Pin size={10} />}{tabLabel(tab.path)}{tab.dirty ? <span className="dirty-dot" /> : null}</button><button className="tab-close" onClick={() => onCloseTab(tab.path)} aria-label={`Close ${tab.path}`}><X size={13} /></button></div>)}<div className="tabs-spacer" /><button className="editor-tool" onClick={() => { setSecondaryActivePath(activePath); setSplitDirection(splitDirection === "vertical" ? null : "vertical"); }} title="Split editor vertically"><Columns2 size={14} /></button><button className="editor-tool" onClick={() => { setSecondaryActivePath(activePath); setSplitDirection(splitDirection === "horizontal" ? null : "horizontal"); }} title="Split editor horizontally"><Rows2 size={14} /></button><button className="run-button" onClick={() => void (isRunning ? onStop() : onRun())} disabled={!active || ![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))} title="Run Python or JavaScript files only"><Play size={15} />{isRunning ? "Stop" : "Run"}</button><button className="save-button" onClick={() => void onSave()} disabled={!active?.dirty || active.kind === "image" || active.kind === "binary"} title="Save file"><Save size={15} /></button><button className="editor-tool" onClick={() => void onSaveAll()} title="Save all (Ctrl+K S)"><Save size={14} /></button></div><div className={`editor-groups ${splitDirection ? `split-${splitDirection}` : ""}`}><div className="editor-group">{renderPane(activePath)}</div>{splitDirection && <div className="editor-group secondary-editor">{renderPane(secondaryActivePath)}</div>}</div>{navigationResults.length > 0 && <section className="navigation-results"><div><strong>Code Navigation</strong><button onClick={() => setNavigationResults([])} aria-label="Close navigation results"><X size={13} /></button></div>{navigationResults.map((item, index) => <button key={`${item.path}:${item.line}:${index}`} onClick={() => window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: item.path, line: item.line } }))}>{item.name ? `${item.name} · ` : ""}{item.path}:{item.line}</button>)}</section>}{lspStatus && <div className="lsp-status" role="status">{lspStatus}</div>}{contextMenu && <div className="tab-context-menu" style={{ left: contextMenu.x, top: contextMenu.y }} onClick={(event) => event.stopPropagation()}><button onClick={() => { useMantisStore.getState().togglePinned(contextMenu.path); setContextMenu(null); }}>{tabs.find((tab) => tab.path === contextMenu.path)?.pinned ? "Unpin tab" : "Pin tab"}</button><button onClick={() => { useMantisStore.getState().closeOthers(contextMenu.path); setContextMenu(null); }}>Close others</button><button onClick={() => { useMantisStore.getState().closeToRight(contextMenu.path); setContextMenu(null); }}>Close to the right</button><button onClick={() => { useMantisStore.getState().closeAll(); setContextMenu(null); }}>Close all</button></div>}</section>;
}

function Welcome({ onOpenWorkspace, recentWorkspaces }: { onOpenWorkspace: () => void; recentWorkspaces: string[] }) {
  return <div className="welcome"><p>Open a folder to start editing your project.</p><div className="welcome-actions"><button className="primary" onClick={onOpenWorkspace}>Open Folder</button></div><div className="welcome-shortcuts"><span><span>Quick Open</span><kbd>Ctrl+P</kbd></span><span><span>Command Palette</span><kbd>Ctrl+Shift+P</kbd></span><span><span>Toggle chat</span><kbd>Ctrl+Alt+B</kbd></span>{recentWorkspaces[0] && <span><span>Recent folder</span><span title={recentWorkspaces[0]}>{recentWorkspaces[0].split("\\").pop()}</span></span>}</div></div>;
}

function ConversationControls() {
  const { workspaceId, conversationId, setConversation, setMessages } = useMantisStore();
  const [items, setItems] = useState<Array<{ conversation_id: string; title: string }>>([]);
  const load = async () => { const conversations = await api.listConversations(workspaceId ?? undefined); setItems(conversations); if (!conversationId && conversations[0]) { const current = await api.getConversation(conversations[0].conversation_id); setConversation(current.conversation_id); setMessages(current.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined }))); } };
  useEffect(() => { void load().catch(() => undefined); }, [workspaceId]);
  const select = async (id: string) => { if (!id) return; const current = await api.getConversation(id); setConversation(id); setMessages(current.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined }))); };
  const create = async () => { const current = await api.createConversation("New conversation", workspaceId ?? undefined); setConversation(current.conversation_id); setMessages([]); await load(); };
  const rename = async () => { if (!conversationId) return; const title = window.prompt("Conversation name", items.find((item) => item.conversation_id === conversationId)?.title ?? "Conversation"); if (title?.trim()) { await api.renameConversation(conversationId, title.trim()); await load(); } };
  const remove = async () => { if (!conversationId || !window.confirm("Delete this conversation?")) return; await api.deleteConversation(conversationId); setConversation(null); setMessages([]); await load(); };
  return <div className="conversation-controls"><select value={conversationId ?? ""} onChange={(event) => void select(event.target.value)} aria-label="Conversation history"><option value="">Conversation history</option>{items.map((item) => <option key={item.conversation_id} value={item.conversation_id}>{item.title}</option>)}</select><button onClick={() => void create()} title="New conversation"><FilePlus2 size={13} /></button><button onClick={() => void rename()} disabled={!conversationId} title="Rename conversation">Rename</button><button onClick={() => void remove()} disabled={!conversationId} title="Delete conversation">Delete</button></div>;
}

function AssistantPanel({ historyReady = true, promptRequest }: { historyReady?: boolean; promptRequest?: { id: number; text: string } | null }) {
  return <UnifiedAssistantPanel historyReady={historyReady} promptRequest={promptRequest} />;
}

function TerminalPanel({ output: _output, workspaceId: _workspaceId, onCommandComplete: _onCommandComplete }: { output: string; workspaceId: string | null; onCommandComplete: () => void }) {
  return null;
}

function SettingsPanel() {
  const { editorFontSize, setEditorFontSize, editorFontFamily, tabSize, insertSpaces, autoSave, formatOnSave, minimap, wordWrap, renderWhitespace, bracketPairColorization, indentGuides, stickyScroll, terminalFontSize, eol, setEditorSetting } = useMantisStore();
  const [modelState, setModelState] = useState<"idle" | "testing" | "success" | "error">("idle");
  const [modelMessage, setModelMessage] = useState("");
  const testModel = async () => { setModelState("testing"); const result = await checkModelHealth(true); if (result.status === "ok") { setModelState("success"); setModelMessage(`Ready · ${Math.round(result.latencyMs ?? 0)} ms`); } else { setModelState("error"); setModelMessage(`Error: ${result.cause ?? "model unavailable"}`); } };
  return <section className="side-panel settings-panel"><div className="panel-heading"><span>Settings</span></div><div className="settings-card"><span>Appearance</span><label className="settings-control">Theme<select value="light" disabled><option value="light">Light</option></select></label><label className="settings-control">Font family<input value={editorFontFamily} onChange={(event) => setEditorSetting("editorFontFamily", event.target.value)} /></label><label className="settings-control">Font size<input type="number" min="10" max="28" value={editorFontSize} onChange={(event) => setEditorFontSize(Number(event.target.value))} /></label><label className="settings-control">Word wrap<select value={wordWrap} onChange={(event) => setEditorSetting("wordWrap", event.target.value as "on" | "off")}><option value="on">On</option><option value="off">Off</option></select></label><label className="settings-control">Minimap<input type="checkbox" checked={minimap} onChange={(event) => setEditorSetting("minimap", event.target.checked)} /></label><label className="settings-control">Whitespace<select value={renderWhitespace} onChange={(event) => setEditorSetting("renderWhitespace", event.target.value as "none" | "boundary" | "all")}><option value="none">None</option><option value="boundary">Boundary</option><option value="all">All</option></select></label></div><div className="settings-card"><span>Editing</span><label className="settings-control">Tab size<input type="number" min="1" max="8" value={tabSize} onChange={(event) => setEditorSetting("tabSize", Number(event.target.value))} /></label><label className="settings-control">Insert spaces<input type="checkbox" checked={insertSpaces} onChange={(event) => setEditorSetting("insertSpaces", event.target.checked)} /></label><label className="settings-control">Auto save<select value={autoSave} onChange={(event) => setEditorSetting("autoSave", event.target.value as typeof autoSave)}><option value="off">Off</option><option value="afterDelay">After delay</option><option value="onFocusChange">On focus change</option></select></label><label className="settings-control">Format on save<input type="checkbox" checked={formatOnSave} onChange={(event) => setEditorSetting("formatOnSave", event.target.checked)} /></label><label className="settings-control">Bracket colors<input type="checkbox" checked={bracketPairColorization} onChange={(event) => setEditorSetting("bracketPairColorization", event.target.checked)} /></label><label className="settings-control">Indent guides<input type="checkbox" checked={indentGuides} onChange={(event) => setEditorSetting("indentGuides", event.target.checked)} /></label><label className="settings-control">Sticky scroll<input type="checkbox" checked={stickyScroll} onChange={(event) => setEditorSetting("stickyScroll", event.target.checked)} /></label><label className="settings-control">Line endings<select value={eol} onChange={(event) => setEditorSetting("eol", event.target.value as typeof eol)}><option value="LF">LF</option><option value="CRLF">CRLF</option></select></label></div><div className="settings-card"><span>Terminal</span><label className="settings-control">Font size<input type="number" min="10" max="24" value={terminalFontSize} onChange={(event) => setEditorSetting("terminalFontSize", Number(event.target.value))} /></label></div><div className="settings-card"><span>Model</span><strong>GPT-OSS 20B</strong><p>Groq · openai/gpt-oss-20b</p><button onClick={() => void testModel()} disabled={modelState === "testing"}>{modelState === "testing" ? "Testing…" : "Test model"}</button>{modelMessage && <p className={modelState === "error" ? "error-text" : "settings-result"}>{modelMessage}</p>}</div></section>;
}

function LegacySettingsPanel() {
  const { editorFontSize, setEditorFontSize, wordWrap, setWordWrap, showExcluded, setShowExcluded, workspaceId, setFiles } = useMantisStore();
  const [modelState, setModelState] = useState<"idle" | "testing" | "success" | "error">("idle");
  const [modelMessage, setModelMessage] = useState("");
  const toggleExcluded = async (value: boolean) => { setShowExcluded(value); if (workspaceId) setFiles(await api.listFiles(workspaceId, value)); };
  const testModel = async () => {
    setModelState("testing");
    setModelMessage("");
    try {
      const result = await api.testModel();
      setModelState("success");
      setModelMessage("Ready · " + Math.round(result.latency_ms) + " ms");
    } catch (reason) {
      setModelState("error");
      setModelMessage(reason instanceof Error ? reason.message : "Model test failed");
    }
  };
  return <section className="side-panel settings-panel"><div className="panel-heading"><span>Settings</span></div><div className="settings-card"><span className="eyebrow">EDITOR</span><label className="settings-control">Font size<input type="number" min="10" max="24" value={editorFontSize} onChange={(event) => setEditorFontSize(Number(event.target.value))} /></label><label className="settings-control">Word wrap<select value={wordWrap} onChange={(event) => setWordWrap(event.target.value as "on" | "off")}><option value="on">On</option><option value="off">Off</option></select></label><label className="settings-control">Show excluded files<input type="checkbox" checked={showExcluded} onChange={(event) => void toggleExcluded(event.target.checked)} /></label></div><div className="settings-card"><span className="eyebrow">MODEL</span><strong>GPT-OSS 20B</strong><p>Groq · openai/gpt-oss-20b</p><button onClick={() => void testModel()} disabled={modelState === "testing"}>{modelState === "testing" ? "Testing…" : "Test model"}</button>{modelMessage && <p className={modelState === "error" ? "error-text" : "settings-result"}>{modelMessage}</p>}</div><div className="settings-card"><span className="eyebrow">SAFETY</span><p>Workspace-scoped context. User-run Python/JavaScript is time-limited and interactive shell commands remain user-only.</p></div></section>;
}

function App() {
  const { autoSave, formatOnSave, eol, reopenClosedTab, setSplitDirection, setSecondaryActivePath } = useMantisStore();
  const setWorkspacePath = useMantisStore((state) => state.setWorkspacePath);
  const [quickOpen, setQuickOpen] = useState(false);
  const [commandPalette, setCommandPalette] = useState(false);
  const [terminalVisible, setTerminalVisible] = useState(true);
  const [sidebarVisible, setSidebarVisible] = useState(true);
  const [closeRequest, setCloseRequest] = useState<{ path: string } | null>(null);
  const { theme, view, setView, workspaceId, workspaceName, activePath, tabs, setWorkspace, openTab, setFiles, clearWorkspace, closeTab, showExcluded, setTabLanguage, renameTabs, removeTabsUnder, setConversation, setMessages, refreshGit } = useMantisStore(); const [assistantOpen, setAssistantOpen] = useState(true); const [error, setError] = useState(""); const [isRunning, setIsRunning] = useState(false); const [runOutput, setRunOutput] = useState("Run a Python or JavaScript file to see output here."); const [connection, setConnection] = useState<"checking" | "online" | "offline">("checking"); const [recentWorkspaces, setRecentWorkspaces] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[]; } catch { return []; } });
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => { if (!workspaceId || !workspaceName) return; let recent: string[] = []; try { recent = JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[]; } catch { recent = []; } const path = recent.find((item) => (item.replace(/\\/g, "/").split("/").pop() ?? item) === workspaceName); if (path) setWorkspacePath(path); }, [workspaceId, workspaceName, setWorkspacePath]);
  useEffect(() => { let mounted = true; void api.health().then(() => { if (mounted) setConnection("online"); }).catch(() => { if (mounted) setConnection("offline"); }); return () => { mounted = false; }; }, []);
  useEffect(() => { if (!workspaceId) return; const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin); const socket = new WebSocket(backend.replace(/^http/, "ws") + `/api/v1/development/workspaces/${workspaceId}/watch`, getCachedSessionToken() ?? undefined); socket.onmessage = (event) => { try { const message = JSON.parse(event.data) as { type: string; paths?: string[] }; if (message.type !== "changes" || !message.paths) return; const state = useMantisStore.getState(); for (const path of message.paths) { const tab = state.tabs.find((item) => item.path === path); if (tab?.dirty) setError(`File changed on disk: ${path}. Keep your changes or reload it manually.`); else void state.refreshTab(path); } void api.listFiles(workspaceId, showExcluded).then(setFiles).catch(() => undefined); } catch { setError("Workspace watcher returned an invalid message."); } }; return () => socket.close(); }, [workspaceId, showExcluded, setFiles]);
  useEffect(() => { let mounted = true; void api.listConversations(workspaceId ?? undefined).then(async (items) => { const conversation = items[0] ?? await api.createConversation(workspaceId ? `${workspaceName ?? "Workspace"} conversation` : `${AGENT_NAME} conversation`, workspaceId ?? undefined); if (!mounted) return; setConversation(conversation.conversation_id); setMessages(conversation.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined }))); }).catch(() => undefined); return () => { mounted = false; }; }, [workspaceId]);
  const rememberWorkspace = (path: string) => { setRecentWorkspaces((current) => { const next = [path, ...current.filter((item) => item !== path)].slice(0, 8); localStorage.setItem("mantis-recent-workspaces", JSON.stringify(next)); return next; }); };
  const openWorkspace = async (requestedPath?: string) => { let path = requestedPath; if (!path && window.mantis) path = await window.mantis.selectWorkspace() ?? undefined; if (!path && !window.mantis) { try { const roots = await api.workspaceRoots(); const hint = roots.policy_configured && roots.roots.length ? `\nConfigured roots:\n${roots.roots.join("\n")}` : ""; path = window.prompt(`Enter the absolute path of a local project folder.${hint}`, recentWorkspaces[0] ?? "") ?? undefined; } catch { path = window.prompt("Enter the absolute path of a local project folder.", recentWorkspaces[0] ?? "") ?? undefined; } } if (!path?.trim()) { setError("Select or enter a project folder to continue."); return; } try { setError(""); const workspace = await api.openWorkspace(path.trim(), showExcluded, true); setWorkspace(workspace.workspace_id, workspace.name, workspace.files); rememberWorkspace(path.trim()); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not open workspace"); } };
  const createFile = async (defaultPath = "main.py") => { if (!workspaceId) { setError("Open a workspace before creating a file."); return; } const path = window.prompt("New file path", defaultPath); if (!path?.trim()) return; try { setError(""); const file = await api.createFile(workspaceId, path.trim()); setFiles(await api.listFiles(workspaceId, showExcluded)); openTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not create file"); } };
  const openFile = async (path: string) => { if (!workspaceId) return; try { const preview = await api.previewFile(workspaceId, path); openTab({ path: preview.path, content: preview.content ?? "", language: preview.language || fileLanguage(preview.path), dirty: false, kind: preview.kind, previewUrl: preview.kind === "image" ? preview.content ?? undefined : undefined, previewMessage: preview.message ?? undefined }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not read file"); } };
  useEffect(() => { const open = (event: Event) => { const detail = (event as CustomEvent<{ path?: string; line?: number; column?: number }>).detail; if (!detail?.path) return; void openFile(detail.path).then(() => { if (detail.line) window.setTimeout(() => { const editor = getActiveEditor(); editor?.revealPositionInCenter({ lineNumber: detail.line!, column: detail.column ?? 1 }); editor?.setPosition({ lineNumber: detail.line!, column: detail.column ?? 1 }); }, 0); }); }; window.addEventListener("mantis:open-file", open); return () => window.removeEventListener("mantis:open-file", open); }, [openFile]);
  const saveFile = async () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active || active.kind === "image" || active.kind === "binary") return; try { await api.saveFile(workspaceId, active.path, active.content); useMantisStore.setState((state) => ({ tabs: state.tabs.map((tab) => tab.path === active.path ? { ...tab, dirty: false } : tab) })); setFiles(await api.listFiles(workspaceId, showExcluded)); useMantisStore.getState().refreshGit(); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not save file"); } };
  useEffect(() => { const onKeyDown = (event: KeyboardEvent) => { if (event.ctrlKey && event.key.toLowerCase() === "s") { event.preventDefault(); void saveFile(); } }; window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown); }, [activePath, tabs, workspaceId]);
  const saveCurrentFile = async () => { if (formatOnSave) await getActiveEditor()?.getAction("editor.action.formatDocument")?.run(); await saveFile(); };
  const saveAllFiles = async () => { for (const tab of tabs.filter((item) => item.dirty && item.kind !== "image" && item.kind !== "binary")) { if (!workspaceId) continue; const content = eol === "CRLF" ? tab.content.replace(/\r?\n/g, "\r\n") : tab.content.replace(/\r\n/g, "\n"); await api.saveFile(workspaceId, tab.path, content); } if (workspaceId) setFiles(await api.listFiles(workspaceId, showExcluded)); useMantisStore.setState((state) => ({ tabs: state.tabs.map((tab) => ({ ...tab, dirty: false })) })); refreshGit(); };
  useEffect(() => { if (autoSave !== "afterDelay") return; const active = tabs.find((tab) => tab.path === activePath); if (!active?.dirty) return; const timer = window.setTimeout(() => void saveCurrentFile(), 1_000); return () => window.clearTimeout(timer); }, [tabs, activePath, autoSave]);
  const closeEditorTab = (path: string) => { const tab = tabs.find((item) => item.path === path); if (tab?.pinned) return; if (tab?.dirty) { setCloseRequest({ path }); return; } closeTab(path); };
  const closeWorkspace = () => { if (tabs.some((tab) => tab.dirty) && !window.confirm("Unsaved changes will be discarded. Close this workspace?")) return; clearWorkspace(); };
  const newWindow = async () => { if (window.mantis) { await window.mantis.newWindow(); return; } window.open(window.location.href, "_blank", "noopener,noreferrer"); };
  const runCode = async () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active) { setError("Open a workspace and file before running code."); return; } if (![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))) { setError("Run is available for Python and JavaScript files only. TypeScript, HTML and stylesheets are not executed as JavaScript."); return; } setIsRunning(true); setRunOutput(`Running ${active.path}...`); try { const result = await api.runCode(workspaceId, active.path, active.content); setRunOutput(`[${result.status}] ${active.path} · ${result.duration_ms} ms\n\n${result.output}`); useMantisStore.getState().refreshGit(); } catch (reason) { const message = reason instanceof Error ? reason.message : "Could not run code"; setError(message); setRunOutput(`[error]\n\n${message}`); } finally { setIsRunning(false); } };
  const connectionLabel = connection === "online" ? "Backend online" : connection === "checking" ? "Checking backend" : "Backend unavailable";
  const commands = useMemo<Keybinding[]>(() => [
    { id: "quick-open", label: "Quick Open", shortcut: "Ctrl+P", run: () => setQuickOpen(true) },
    { id: "command-palette", label: "Command Palette", shortcut: "Ctrl+Shift+P", run: () => setCommandPalette(true) },
    { id: "go-to-line", label: "Go to Line", shortcut: "Ctrl+G", run: () => setQuickOpen(true) },
    { id: "go-to-symbol", label: "Go to Symbol in File", shortcut: "Ctrl+Shift+O", run: () => getActiveEditor()?.trigger("mantis", "editor.action.quickOutline", null) },
    { id: "save-file", label: "Save File", shortcut: "Ctrl+S", run: () => void saveCurrentFile() },
    { id: "save-all", label: "Save All", shortcut: "Ctrl+K S", run: () => void saveAllFiles() },
    { id: "reopen-closed", label: "Reopen Closed Editor", shortcut: "Ctrl+Shift+T", run: reopenClosedTab },
    { id: "toggle-terminal", label: "Toggle Terminal", shortcut: "Ctrl+`", run: () => setTerminalVisible((value) => !value) },
    { id: "toggle-assistant", label: "Toggle Assistant", shortcut: "Ctrl+Alt+B", run: () => setAssistantOpen((value) => !value) },
    { id: "split-vertical", label: "Split Editor Vertically", shortcut: "", run: () => { setSecondaryActivePath(activePath); setSplitDirection("vertical"); } },
  ], [activePath, reopenClosedTab, saveAllFiles, saveCurrentFile, setSecondaryActivePath, setSplitDirection]);
  useEffect(() => { const onKeyDown = (event: KeyboardEvent) => { if (event.ctrlKey && event.key.toLowerCase() === "k") { const next = () => { window.setTimeout(() => undefined, 0); }; if (event.shiftKey) { event.preventDefault(); void saveAllFiles(); } else { const handler = (nextEvent: KeyboardEvent) => { if (nextEvent.key.toLowerCase() === "s") { nextEvent.preventDefault(); void saveAllFiles(); } if (nextEvent.key.toLowerCase() === "o") { nextEvent.preventDefault(); void openWorkspace(); } window.removeEventListener("keydown", handler, true); }; window.addEventListener("keydown", handler, true); next(); } return; } if (event.ctrlKey && event.key.toLowerCase() === "s") { event.preventDefault(); void saveCurrentFile(); return; } const command = findKeybinding(commands, event); if (!command) return; event.preventDefault(); command.run(); }; window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown); }, [commands, openWorkspace, saveAllFiles, saveCurrentFile]);
  const activeTab = tabs.find((tab) => tab.path === activePath);
  const languageOptions = ["plaintext", "python", "javascript", "typescript", "html", "css", "scss", "json", "yaml", "xml", "markdown", "sql", "java", "kotlin", "cpp", "c", "powershell", "shell", "go", "rust", "ini", "dockerfile"];
  return null;
}

async function saveTabToDisk(workspaceId: string, tab: OpenTab, eol: "LF" | "CRLF"): Promise<void> {
  const content = eol === "CRLF" ? tab.content.replace(/\r?\n/g, "\r\n") : tab.content.replace(/\r\n/g, "\n");
  await api.saveFile(workspaceId, tab.path, content);
  useMantisStore.setState((current) => ({ tabs: current.tabs.map((item) => item.path === tab.path ? { ...item, content, dirty: false } : item) }));
}

function PhaseOneApp() {
  const state = useMantisStore();
  const { theme, view, setView, workspaceId, workspaceName, activePath, tabs, problems, selection, setWorkspace, openTab, setFiles, clearWorkspace, closeTab: closeStoreTab, showExcluded, setTabLanguage, renameTabs, removeTabsUnder, refreshGit, autoSave, formatOnSave, eol, reopenClosedTab, setSecondaryActivePath, setSplitDirection } = state;
  const [assistantOpen, setAssistantOpen] = useState(true);
  const [assistantPromptRequest, setAssistantPromptRequest] = useState<{ id: number; text: string } | null>(null);
  const [error, setError] = useState("");
  const [isRunning, setIsRunning] = useState(false);
  const [runOutput, setRunOutput] = useState("Run a Python or JavaScript file to see output here.");
  const [connection, setConnection] = useState<"checking" | "online" | "offline">("checking"); const [workspaceRestoreComplete, setWorkspaceRestoreComplete] = useState(false); const restoreStartedRef = useRef(false);
  const [recentWorkspaces, setRecentWorkspaces] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[]; } catch { return []; } });
  const [workspaceFolders, setWorkspaceFolders] = useState<WorkspaceFolderEntry[]>(readWorkspaceFolders);
  const [quickOpen, setQuickOpen] = useState(false);
  const [commandPalette, setCommandPalette] = useState(false);
  const [terminalVisible, setTerminalVisible] = useState(true);
  const [sidebarVisible, setSidebarVisible] = useState(true);
  const [closeRequest, setCloseRequest] = useState<string | null>(null);
  const runSocketRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    const openPalette = () => setCommandPalette(true);
    const toggleSidebar = () => setSidebarVisible((value) => !value);
    const toggleAssistant = () => setAssistantOpen((value) => !value);
    const toggleTerminal = () => setTerminalVisible((value) => !value);
    window.addEventListener("mantis:open-command-palette", openPalette);
    window.addEventListener("mantis:toggle-sidebar", toggleSidebar);
    window.addEventListener("mantis:toggle-assistant", toggleAssistant);
    window.addEventListener("mantis:toggle-terminal", toggleTerminal);
    return () => {
      window.removeEventListener("mantis:open-command-palette", openPalette);
      window.removeEventListener("mantis:toggle-sidebar", toggleSidebar);
      window.removeEventListener("mantis:toggle-assistant", toggleAssistant);
      window.removeEventListener("mantis:toggle-terminal", toggleTerminal);
    };
  }, []);
  useEffect(() => { document.querySelector<HTMLElement>(".workspace-layout")?.classList.toggle("sidebar-hidden", !sidebarVisible); }, [sidebarVisible]);

  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => {
    const current = useMantisStore.getState();
    if (current.workspaceId && current.workspaceName && current.workspacePath) {
      localStorage.setItem(ACTIVE_WORKSPACE_STORAGE_KEY, JSON.stringify({ workspace_id: current.workspaceId, workspace_name: current.workspaceName, workspace_path: current.workspacePath }));
    }
  }, []);
  useEffect(() => { let mounted = true; void api.health().then(() => { if (mounted) setConnection("online"); }).catch(() => { if (mounted) setConnection("offline"); }); return () => { mounted = false; }; }, []);
  useEffect(() => { if (!workspaceId) return; const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin); const socket = new WebSocket(backend.replace(/^http/, "ws") + `/api/v1/development/workspaces/${workspaceId}/watch`, getCachedSessionToken() ?? undefined); socket.onmessage = (event) => { try { const message = JSON.parse(event.data) as { type: string; paths?: string[] }; if (message.type !== "changes" || !message.paths) return; for (const path of message.paths) { const tab = useMantisStore.getState().tabs.find((item) => item.path === path); if (tab?.dirty) setError(`File changed on disk: ${path}. Reload it after saving or discarding local changes.`); else void useMantisStore.getState().refreshTab(path); } void api.listFiles(workspaceId, showExcluded).then(setFiles).catch(() => undefined); } catch { setError("Workspace watcher returned an invalid message."); } }; return () => socket.close(); }, [workspaceId, showExcluded]);
  const rememberWorkspace = (path: string) => { setRecentWorkspaces((current) => { const next = [path, ...current.filter((item) => item !== path)].slice(0, 8); localStorage.setItem("mantis-recent-workspaces", JSON.stringify(next)); return next; }); };
  const rememberWorkspaceFolder = (path: string, name: string) => { const next = workspaceFolders.some((folder) => sameWorkspacePath(folder.path, path)) ? workspaceFolders : [...workspaceFolders, { path, name }]; setWorkspaceFolders(next); localStorage.setItem(WORKSPACE_FOLDERS_STORAGE_KEY, JSON.stringify(next)); };
  const openWorkspace = async (requestedPath?: string) => { let path = requestedPath; if (!path && window.mantis) path = await window.mantis.selectWorkspace() ?? undefined; if (!path && !window.mantis) path = window.prompt("Enter the absolute path of a local project folder.", recentWorkspaces[0] ?? "") ?? undefined; if (!path?.trim()) { setError("Select or enter a project folder to continue."); return; } const normalizedPath = path.trim().replace(/^(['""])(.*)\1$/, "$2").trim(); if (!normalizedPath) { setError("Enter a valid absolute folder path."); return; } const trustKey = `mantis-trust:${normalizedPath}`; if (localStorage.getItem(trustKey) !== "trusted" && !window.confirm(`Mantis needs permission to read and edit files in this folder. Click OK to trust and open it:\n\n${normalizedPath}`)) { setError("Workspace was not trusted."); return; } localStorage.setItem(trustKey, "trusted"); try { const workspace = await api.openWorkspace(normalizedPath, showExcluded, true); setWorkspace(workspace.workspace_id, workspace.name, workspace.files, workspace.workspace_path); rememberWorkspace(workspace.workspace_path); rememberWorkspaceFolder(workspace.workspace_path, workspace.name); setError(""); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not open workspace"); } };
  useEffect(() => {
    if (connection !== "online" || workspaceRestoreComplete || restoreStartedRef.current) return;
    if (workspaceId) { setWorkspaceRestoreComplete(true); return; }
    restoreStartedRef.current = true;

    let savedWorkspace: { workspace_id: string; workspace_name: string; workspace_path: string } | null = null;
    try {
      const stored = localStorage.getItem(ACTIVE_WORKSPACE_STORAGE_KEY);
      if (stored === "closed") { setWorkspaceRestoreComplete(true); return; }
      if (stored) savedWorkspace = JSON.parse(stored) as typeof savedWorkspace;
      else {
        const recent = JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[];
        if (recent[0]) savedWorkspace = { workspace_id: "", workspace_name: "", workspace_path: recent[0] };
      }
    } catch { savedWorkspace = null; }

    if (!savedWorkspace?.workspace_path) { setWorkspaceRestoreComplete(true); return; }
    const target = savedWorkspace;
    void (async () => {
      try {
        if (target.workspace_id && target.workspace_name) {
          try {
            const files = await api.listFiles(target.workspace_id, showExcluded);
            setWorkspace(target.workspace_id, target.workspace_name, files, target.workspace_path);
            return;
          } catch { /* The backend restarted; reopen the saved path to register it again. */ }
        }
        await openWorkspace(target.workspace_path);
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : "Could not restore the previous workspace");
      } finally {
        setWorkspaceRestoreComplete(true);
      }
    })();
  }, [connection, openWorkspace, setWorkspace, setWorkspaceRestoreComplete, showExcluded, workspaceId, workspaceRestoreComplete]);

  useEffect(() => { const openFolder = () => void openWorkspace(); window.addEventListener("mantis:open-folder", openFolder); return () => window.removeEventListener("mantis:open-folder", openFolder); }, [openWorkspace]);
  const openFile = async (path: string) => { if (!workspaceId) return; try { const preview = await api.previewFile(workspaceId, path); openTab({ path: preview.path, content: preview.content ?? "", language: preview.language || fileLanguage(preview.path), dirty: false, kind: preview.kind, previewUrl: preview.kind === "image" ? preview.content ?? undefined : undefined, previewMessage: preview.message ?? undefined }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not read file"); } };
  const createFile = async (defaultPath = "main.py") => { if (!workspaceId) { setError("Open a workspace before creating a file."); return; } const path = window.prompt("New file path", defaultPath); if (!path?.trim()) return; try { const file = await api.createFile(workspaceId, path.trim()); setFiles(await api.listFiles(workspaceId, showExcluded)); openTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not create file"); } };
  const saveFile = async () => { const active = useMantisStore.getState().tabs.find((tab) => tab.path === useMantisStore.getState().activePath); if (!workspaceId || !active || active.kind === "image" || active.kind === "binary") return; try { if (formatOnSave) await getActiveEditor()?.getAction("editor.action.formatDocument")?.run(); const content = eol === "CRLF" ? active.content.replace(/\r?\n/g, "\r\n") : active.content.replace(/\r\n/g, "\n"); await api.saveFile(workspaceId, active.path, content); await api.recordHistory(workspaceId, active.path, content).catch(() => undefined); useMantisStore.setState((current) => ({ tabs: current.tabs.map((tab) => tab.path === active.path ? { ...tab, content, dirty: false } : tab) })); setFiles(await api.listFiles(workspaceId, showExcluded)); refreshGit(); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not save file"); } };
  const saveAll = async () => { for (const tab of tabs.filter((item) => item.dirty && item.kind !== "image" && item.kind !== "binary")) { if (!workspaceId) continue; const content = eol === "CRLF" ? tab.content.replace(/\r?\n/g, "\r\n") : tab.content.replace(/\r\n/g, "\n"); await api.saveFile(workspaceId, tab.path, content); await api.recordHistory(workspaceId, tab.path, content).catch(() => undefined); } if (workspaceId) setFiles(await api.listFiles(workspaceId, showExcluded)); useMantisStore.setState((current) => ({ tabs: current.tabs.map((tab) => ({ ...tab, dirty: false })) })); refreshGit(); };
  useEffect(() => { if (autoSave !== "afterDelay") return; const active = tabs.find((tab) => tab.path === activePath); if (!active?.dirty) return; const timer = window.setTimeout(() => void saveFile(), 1_000); return () => window.clearTimeout(timer); }, [tabs, activePath, autoSave]);
  const closeEditorTab = (path: string) => { const tab = tabs.find((item) => item.path === path); if (tab?.pinned) return; if (tab?.dirty) setCloseRequest(path); else closeStoreTab(path); };
  const resolveClose = async (decision: "save" | "discard" | "cancel") => { const path = closeRequest; setCloseRequest(null); if (!path || decision === "cancel") return; if (decision === "save") { const tab = useMantisStore.getState().tabs.find((item) => item.path === path); if (workspaceId && tab) await saveTabToDisk(workspaceId, tab, eol); } closeStoreTab(path); };
  const closeWorkspace = () => { if (tabs.some((tab) => tab.dirty) && !window.confirm("Unsaved changes will be discarded. Close this workspace?")) return; clearWorkspace(); };
  const runCode = async () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active) { setError("Open a workspace and file before running code."); return; } if (![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))) { setError("Run is available for Python and JavaScript files only."); return; } setIsRunning(true); setRunOutput(`Running ${active.path}...`); try { const result = await api.runCode(workspaceId, active.path, active.content); setRunOutput(`[${result.status}] ${active.path} · ${result.duration_ms} ms\n\n${result.output}`); refreshGit(); } catch (reason) { const message = reason instanceof Error ? reason.message : "Could not run code"; setError(message); setRunOutput(`[error]\n\n${message}`); } finally { setIsRunning(false); } };
  const stopRun = () => { if (runSocketRef.current?.readyState === WebSocket.OPEN) runSocketRef.current.send(JSON.stringify({ type: "stop" })); };
  const runCodeStream = () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active) { setError("Open a workspace and file before running code."); return; } if (![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))) { setError("Run is available for Python and JavaScript files only."); return; } const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin); const socket = new WebSocket(backend.replace(/^http/, "ws") + "/api/v1/development/workspaces/" + workspaceId + "/run/stream", getCachedSessionToken() ?? undefined); runSocketRef.current = socket; setIsRunning(true); setRunOutput("[run] Starting " + active.path + "\n"); socket.onopen = () => socket.send(JSON.stringify({ path: active.path, content: active.content })); socket.onmessage = (event) => { try { const message = JSON.parse(event.data) as { type: string; channel?: string; data?: string; message?: string; status?: string; exit_code?: number | null; duration_ms?: number }; if (message.type === "output") setRunOutput((current) => current + (message.channel === "stderr" ? "[stderr] " : "") + (message.data ?? "")); else if (message.type === "timeout") setRunOutput((current) => current + "\n[timeout]"); else if (message.type === "error") { setError(message.message ?? "Run failed."); setRunOutput((current) => current + "\n[error] " + (message.message ?? "Run failed.")); setIsRunning(false); } else if (message.type === "exit") { setRunOutput((current) => current + "\n[" + message.status + "] exit code " + (message.exit_code ?? "none") + " · " + (message.duration_ms ?? 0) + " ms"); setIsRunning(false); refreshGit(); if (runSocketRef.current === socket) runSocketRef.current = null; } } catch { setError("Run stream returned an invalid message."); setIsRunning(false); } }; socket.onerror = () => { setError("Could not connect to the run stream."); setIsRunning(false); }; socket.onclose = () => { if (runSocketRef.current === socket) runSocketRef.current = null; }; };
  const commands = useMemo<Keybinding[]>(() => [{ id: "quick-open", label: "Quick Open", shortcut: "Ctrl+P", run: () => setQuickOpen(true) }, { id: "command-palette", label: "Command Palette", shortcut: "Ctrl+Shift+P", run: () => setCommandPalette(true) }, { id: "go-to-line", label: "Go to Line", shortcut: "Ctrl+G", run: () => setQuickOpen(true) }, { id: "go-to-symbol", label: "Go to Symbol in File", shortcut: "Ctrl+Shift+O", run: () => getActiveEditor()?.trigger("mantis", "editor.action.quickOutline", null) }, { id: "save", label: "Save File", shortcut: "Ctrl+S", run: () => void saveFile() }, { id: "save-all", label: "Save All", shortcut: "Ctrl+K S", run: () => void saveAll() }, { id: "reopen", label: "Reopen Closed Editor", shortcut: "Ctrl+Shift+T", run: reopenClosedTab }, { id: "terminal", label: "Toggle Terminal", shortcut: "Ctrl+`", run: () => setTerminalVisible((value) => !value) }, { id: "assistant", label: "Toggle Assistant", shortcut: "Ctrl+Alt+B", run: () => setAssistantOpen((value) => !value) }, { id: "split", label: "Split Editor", shortcut: "", run: () => { setSecondaryActivePath(activePath); setSplitDirection("vertical"); } }], [activePath, autoSave, eol, formatOnSave, reopenClosedTab, saveAll, saveFile, setSecondaryActivePath, setSplitDirection]);
  useEffect(() => {
    const focusTerminalShortcut = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.key === "`") {
        event.preventDefault();
        event.stopImmediatePropagation();
        setTerminalVisible(true);
        window.setTimeout(() => window.dispatchEvent(new Event("mantis:focus-terminal")), 0);
      }
    };
    window.addEventListener("keydown", focusTerminalShortcut, true);
    return () => window.removeEventListener("keydown", focusTerminalShortcut, true);
  }, []);
  useEffect(() => { const onKeyDown = (event: KeyboardEvent) => { if (event.ctrlKey && event.key.toLowerCase() === "k") { const chord = (nextEvent: KeyboardEvent) => { if (nextEvent.key.toLowerCase() === "s") { nextEvent.preventDefault(); void saveAll(); } if (nextEvent.key.toLowerCase() === "o") { nextEvent.preventDefault(); void openWorkspace(); } window.removeEventListener("keydown", chord, true); }; window.addEventListener("keydown", chord, true); return; } const command = findKeybinding(commands, event); if (!command) return; event.preventDefault(); command.run(); }; window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown); }, [commands]);
  const activeTab = tabs.find((tab) => tab.path === activePath);
  const languageOptions = ["plaintext", "python", "javascript", "typescript", "html", "css", "scss", "json", "yaml", "xml", "markdown", "sql", "java", "kotlin", "cpp", "c", "powershell", "shell", "go", "rust", "ini", "dockerfile"];
  const openApprovalEdit = () => {
    setAssistantPromptRequest({ id: performance.now(), text: "/fix " });
    setAssistantOpen(true);
  };
  return <div className="app-shell"><ActivityBar view={view} setView={setView} onRun={runCodeStream} onStop={stopRun} canRun={Boolean(workspaceId && activeTab && [".py", ".js", ".mjs", ".cjs"].some((suffix) => activeTab.path.toLowerCase().endsWith(suffix)))} isRunning={isRunning} assistantOpen={assistantOpen} setAssistantOpen={setAssistantOpen} /><header className="titlebar"><div className="titlebar-brand"><FileMenu onOpenWorkspace={() => void openWorkspace()} onNewFile={() => void createFile()} onNewTextFile={() => void createFile("untitled.txt")} onNewWindow={() => window.open(window.location.href, "_blank", "noopener,noreferrer")} onOpenRecent={(path) => void openWorkspace(path)} recentWorkspaces={recentWorkspaces} onCloseWorkspace={closeWorkspace} canClose={Boolean(workspaceId)} /><span className="workspace-title">{workspaceName ?? "No workspace"}</span></div><nav className="feature-shortcuts" aria-label="Mantis features"><button className={assistantOpen ? "active" : ""} onClick={() => setAssistantOpen(true)}><MessageSquare size={14} />Assistant</button><button className={view === "explorer" ? "active" : ""} onClick={() => setView("explorer")}><Files size={14} />Workspace</button><button title="Start an edit request. Mantis will show a diff for your approval." onClick={openApprovalEdit}><Wrench size={14} />Edit (approval)</button><button className={view === "github" ? "active" : ""} onClick={() => setView("github")}><Github size={14} />GitHub</button></nav><div className="titlebar-actions"><span className="connection-pill"><span className={`status-dot ${connection === "online" ? "online" : connection === "checking" ? "checking" : "offline"}`} />{connection === "online" ? "Mantis backend online" : connection === "checking" ? "Checking Mantis backend" : "Mantis backend unavailable"}</span><button onClick={() => setAssistantOpen((value) => !value)} title="Toggle Mantis AI"><PanelRight size={16} /></button><button onClick={closeWorkspace} disabled={!workspaceId} title="Close workspace"><X size={16} /></button></div></header><main className={`workspace-layout ${assistantOpen ? "assistant-visible" : ""}`}><div className="left-pane">{view === "explorer" && <ExplorerPanel onOpen={(path) => void openFile(path)} onWorkspace={(path) => void openWorkspace(path)} onNewFile={() => void createFile()} onRename={renameTabs} onDelete={removeTabsUnder} workspaceFolders={workspaceFolders} workspacePath={state.workspacePath} />}{view === "search" && <SearchPanel onOpen={(path) => void openFile(path)} />}{(view === "source-control" || view === "github") && <SourceControlPanel key={view} view={view} onOpen={(path) => void openFile(path)} onOpenWorkspace={openWorkspace} />}{view === "problems" && <ProblemsPanel onOpen={(path) => void openFile(path)} />}{view === "settings" && <SettingsPanel />}</div><EditorArea onSave={saveFile} onSaveAll={saveAll} onRun={runCodeStream} onStop={stopRun} onCloseTab={closeEditorTab} isRunning={isRunning} />{terminalVisible && <TerminalTabsPanel workspaceId={workspaceId} selection={selection} output={runOutput} isRunning={isRunning} onStop={stopRun} onCommandComplete={refreshGit} terminalFontSize={state.terminalFontSize} />}{assistantOpen && <AssistantPanel historyReady={workspaceRestoreComplete} promptRequest={assistantPromptRequest} />}</main><footer className="statusbar"><span><GitBranch size={13} />aniruddh</span><span>{workspaceId ? `Workspace: ${workspaceName}` : "No workspace selected"}</span><span className="statusbar-spacer" />{activeTab && <label className="status-language">Language<select value={activeTab.language} onChange={(event) => setTabLanguage(activeTab.path, event.target.value)}>{languageOptions.map((language) => <option key={language} value={language}>{language}</option>)}</select></label>}<span>Problems: {problems.length}</span>{error && <span className="status-error">{error}<button onClick={() => setError("")}><X size={12} /></button></span>}<span><ShieldCheck size={13} />Local safety boundary</span><span>UTF-8</span></footer>{quickOpen && <QuickOpen onOpen={(path) => void openFile(path)} onClose={() => setQuickOpen(false)} />}{commandPalette && <CommandPalette commands={commands} onClose={() => setCommandPalette(false)} />}{closeRequest && <div className="modal-backdrop"><section className="close-dialog" role="dialog" aria-label="Unsaved changes"><strong>Save changes to {closeRequest}?</strong><p>This file has unsaved changes.</p><div><button onClick={() => void resolveClose("save")}><span>Save</span></button><button onClick={() => void resolveClose("discard")}><span>Don't Save</span></button><button onClick={() => void resolveClose("cancel")}><span>Cancel</span></button></div></section></div>}</div>;
}

function ModelHealthPill() {
  const [health, setHealth] = useState<ModelHealth>({ status: "error", cause: "checking" });
  useEffect(() => {
    const onHealth = (event: Event) => { const detail = (event as CustomEvent<typeof health>).detail; if (detail) setHealth(detail); };
    window.addEventListener("mantis:model-health", onHealth);
    void checkModelHealth().then(setHealth);
    return () => window.removeEventListener("mantis:model-health", onHealth);
  }, []);
  const label = health.status === "ok" ? "Backend online, Model OK" : health.cause === "checking" ? "Checking backend and model" : `Model error: ${(health.cause ?? "unavailable").slice(0, 120)}`;
  return <span className={`model-health-pill ${health.status}`} title={label} aria-label={label}><span className={`status-dot ${health.status === "ok" ? "online" : health.cause === "checking" ? "checking" : "offline"}`} /></span>;
}

function PhaseSixShell() {
  const view = useMantisStore((state) => state.view);
  const workspaceName = useMantisStore((state) => state.workspaceName);
  const dirty = useMantisStore((state) => state.tabs.some((tab) => tab.dirty));
  const showExcluded = useMantisStore((state) => state.showExcluded);
  const setWorkspace = useMantisStore((state) => state.setWorkspace);
  useEffect(() => {
  const title = `${dirty ? "* " : ""}${workspaceName ?? "No workspace"} — ${APP_NAME}`;
    document.title = title;
    window.mantis?.setTitle?.(title);
  }, [workspaceName, dirty]);
  useEffect(() => {
    const title = `${dirty ? "* " : ""}${workspaceName ?? "Welcome"}`;
    document.title = title;
    window.mantis?.setTitle?.(title);
    const titleElement = document.querySelector<HTMLElement>(".workspace-title");
    if (titleElement) titleElement.textContent = workspaceName ?? "Welcome";
  }, [workspaceName, dirty]);
  useEffect(() => {
    const prevent = (event: DragEvent) => event.preventDefault();
    const drop = (event: DragEvent) => {
      event.preventDefault();
      const dropped = event.dataTransfer?.files?.[0] as (File & { path?: string }) | undefined;
      const path = dropped?.path;
      if (!path || !window.confirm(`Open dropped folder?\n\n${path}`)) return;
      void api.openWorkspace(path, showExcluded, true).then((workspace) => setWorkspace(workspace.workspace_id, workspace.name, workspace.files, path)).catch(() => undefined);
    };
    window.addEventListener("dragover", prevent);
    window.addEventListener("drop", drop);
    return () => { window.removeEventListener("dragover", prevent); window.removeEventListener("drop", drop); };
  }, [setWorkspace, showExcluded]);
  return <><PhaseOneApp /><ModelHealthPill />{view === "productivity" && <div className="productivity-overlay"><ProductivityPanel /></div>}{view === "developer-tools" && <div className="developer-tools-overlay"><DeveloperToolsPanel /></div>}{view === "extensions" && <div className="extensions-overlay"><ExtensionsPanel /></div>}{view === "agent-insights" && <div className="agent-insights-overlay"><AgentInsightsPanel /></div>}{view === "ai-usage" && <div className="agent-insights-overlay"><UsageDashboardPanel /></div>}</>;
}

export default PhaseSixShell;
