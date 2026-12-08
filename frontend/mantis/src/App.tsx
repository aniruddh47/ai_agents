import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Editor, { DiffEditor } from "@monaco-editor/react";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import {
  Bot, ChevronDown, ChevronRight, FileCode2, FileText, Files, Folder,
  FilePlus2, FolderOpen, FolderPlus, GitBranch, MessageSquare, PanelRight, Play, RefreshCw,
  Save, Search, Send, Settings, ShieldCheck, SquareTerminal, X,
} from "lucide-react";
import { api } from "./services/api";
import { useMantisStore } from "./stores/useMantisStore";
import { EditModePanel } from "./components/EditModePanel";
import { AgentModePanel } from "./components/AgentModePanel";
import type { ChangeSet, GitStatus, MantisMode, SearchResult, View, WorkspaceFile } from "./types/models";
import { fileLanguage } from "./utils/fileLanguage";

function MantisMark({ compact = false }: { compact?: boolean }) {
  return <div className={compact ? "mantis-mark compact" : "mantis-mark"} aria-label="Mantis"><svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4c-4.2 0-7.5 2.8-7.5 6.5 0 2.2 1.1 3.9 2.8 5.1-2.2.5-4.1 1.8-5.6 3.6l2.1 1.7c1.5-1.7 3.3-2.5 5.4-2.6v5.5h2v-5.5h1.6v5.5h2v-5.5c2.1.1 3.9.9 5.4 2.6l2.1-1.7c-1.5-1.8-3.4-3.1-5.6-3.6 1.7-1.2 2.8-2.9 2.8-5.1C23.5 6.8 20.2 4 16 4Zm-4.4 6.2c.8-1.6 2.4-2.4 4.4-2.4s3.6.8 4.4 2.4c-.8 1-2.3 1.7-4.4 1.7s-3.6-.7-4.4-1.7Z" /></svg>{!compact && <span>Mantis</span>}</div>;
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
  return <div className="file-menu" ref={menuRef}>
    <button className="file-menu-trigger" onClick={() => setOpen((value) => !value)} aria-expanded={open}>File</button>
    {open && <div className="file-menu-popover" role="menu">
      <button className="file-menu-item" onClick={() => action(onNewTextFile)}><FileText size={15} /><span>New Text File</span><kbd>Ctrl+N</kbd></button>
      <button className="file-menu-item" onClick={() => action(onNewFile)}><FilePlus2 size={15} /><span>New File...</span><kbd>Ctrl+Alt+N</kbd></button>
      <button className="file-menu-item" onClick={() => action(onNewWindow)}><Files size={15} /><span>New Window</span><kbd>Ctrl+Shift+N</kbd></button>
      <div className="file-menu-divider" />
      <button className="file-menu-item" onClick={() => action(onOpenWorkspace)}><FolderOpen size={15} /><span>Open Folder...</span><kbd>Ctrl+K Ctrl+O</kbd></button>
      <button className="file-menu-item disabled" disabled><FolderOpen size={15} /><span>Open Workspace from File...</span></button>
      {recentWorkspaces.length ? recentWorkspaces.slice(0, 5).map((path) => <button className="file-menu-item" key={path} onClick={() => action(() => onOpenRecent(path))}><FolderOpen size={15} /><span title={path}>{path.split("\\").pop() || path}</span></button>) : <button className="file-menu-item disabled" disabled><RefreshCw size={15} /><span>Open Recent</span><ChevronRight size={14} /></button>}
      <div className="file-menu-divider" />
      <button className="file-menu-item" onClick={() => action(onCloseWorkspace)} disabled={!canClose}><X size={15} /><span>Close Folder</span></button>
    </div>}
  </div>;
}

function ActivityBar({ view, setView, assistantOpen, setAssistantOpen }: { view: View; setView: (view: View) => void; assistantOpen: boolean; setAssistantOpen: (open: boolean) => void }) {
  const button = (label: string, icon: ReactNode, active: boolean, action: () => void, disabled = false) => <button className={`activity-button ${active ? "active" : ""}`} onClick={action} title={disabled ? `${label} — upcoming` : label} disabled={disabled}>{icon}</button>;
  return <aside className="activity-bar"><MantisMark compact /><div className="activity-group">{button("Explorer", <Files size={19} />, view === "explorer", () => setView("explorer"))}{button("Search", <Search size={19} />, view === "search", () => setView("search"))}{button("Source control", <GitBranch size={19} />, view === "source-control", () => setView("source-control"))}{button("Run and debug", <Play size={19} />, false, () => undefined, true)}{button("Edit mode", <FileCode2 size={19} />, false, () => useMantisStore.getState().setMode("edit"))}{button("Agent mode", <Bot size={19} />, false, () => useMantisStore.getState().setMode("agent"))}{button("AI assistant", <MessageSquare size={19} />, assistantOpen, () => setAssistantOpen(!assistantOpen))}</div><div className="activity-bottom">{button("Settings", <Settings size={18} />, view === "settings", () => setView("settings"))}</div></aside>;
}

function FileIcon({ path }: { path: string }) {
  const extension = path.split(".").pop()?.toLowerCase() ?? "file";
  const codeFile = ["py", "js", "jsx", "ts", "tsx", "css", "scss", "html", "xml", "sql", "json", "yaml", "yml", "java", "kt", "cpp", "cc", "c", "h", "hpp", "ps1"].includes(extension);
  return <span className={`file-icon file-icon-${extension}`} title={`.${extension} file`}>{codeFile ? <FileCode2 size={14} /> : <FileText size={14} />}</span>;
}

type FileTreeNode = { name: string; path: string; kind: "file" | "directory"; children: FileTreeNode[] };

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

function ExplorerPanel({ onOpen, onWorkspace, onNewFile, onRename, onDelete }: { onOpen: (path: string) => void; onWorkspace: () => void; onNewFile: () => void; onRename: (source: string, destination: string) => void; onDelete: (path: string) => void }) {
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
  return <section className="side-panel explorer-panel"><div className="panel-heading"><span>Explorer</span><div className="panel-actions"><button onClick={onWorkspace} title="Open workspace"><FolderOpen size={15} /></button><button onClick={onNewFile} disabled={!workspaceId} title="New file"><FilePlus2 size={14} /></button><button onClick={() => void createFolder()} disabled={!workspaceId} title="New folder"><FolderPlus size={14} /></button><button onClick={() => void refresh()} disabled={!workspaceId} title="Refresh files"><RefreshCw size={14} /></button></div></div><button className="workspace-picker" onClick={onWorkspace}><FolderOpen size={15} /><span>{workspaceName ?? "Open a project folder"}</span><ChevronDown size={14} /></button>{!workspaceId ? <div className="empty-panel"><Folder size={24} /><span>Choose a local folder to begin.</span></div> : <div className="file-tree">{tree.map((node) => renderNode(node, 0))}</div>}</section>;
}

function SearchPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const workspaceId = useMantisStore((state) => state.workspaceId); const [query, setQuery] = useState(""); const [results, setResults] = useState<SearchResult[]>([]); const [error, setError] = useState("");
  const search = async () => { if (!workspaceId || !query.trim()) return; try { setError(""); setResults(await api.search(workspaceId, query.trim())); } catch (reason) { setError(reason instanceof Error ? reason.message : "Search failed"); } };
  return <section className="side-panel"><div className="panel-heading"><span>Search</span></div><div className="search-box"><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === "Enter" && void search()} placeholder="Search workspace" /><Search size={15} /></div>{error && <p className="error-text">{error}</p>}<div className="search-results">{results.map((result) => <button key={`${result.path}:${result.line}`} onClick={() => onOpen(result.path)}><span>{result.path}:{result.line}</span><small>{result.preview}</small></button>)}</div></section>;
}

function GitPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [diff, setDiff] = useState("");
  const [error, setError] = useState("");
  const refresh = async () => { if (!workspaceId) return; try { setError(""); setStatus(await api.gitStatus(workspaceId)); setDiff((await api.gitDiff(workspaceId)).diff); } catch (reason) { setError(reason instanceof Error ? reason.message : "Git status failed"); } };
  useEffect(() => { void refresh(); }, [workspaceId]);
  const stage = async (path: string) => { if (!workspaceId) return; await api.gitStage(workspaceId, [path]); await refresh(); };
  const unstage = async (path: string) => { if (!workspaceId) return; await api.gitUnstage(workspaceId, [path]); await refresh(); };
  return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div>{error ? <p className="error-text">{error}</p> : !workspaceId ? <div className="empty-panel"><GitBranch size={24} /><span>Open a workspace to inspect Git.</span></div> : !status?.is_repository ? <div className="empty-panel"><GitBranch size={24} /><span>This workspace is not a Git repository.</span></div> : <><div className="git-branch"><GitBranch size={14} />{status.branch ?? "HEAD"}</div><div className="git-file-list">{status.files.length ? status.files.map((file) => <div className="git-file-row" key={file.path}><button onClick={() => onOpen(file.path)} title="Open file"><span className="git-badge">{file.index !== " " ? file.index : file.worktree}</span>{file.path}</button><span className="git-actions">{file.index === " " && file.worktree !== " " ? <button onClick={() => void stage(file.path)} title="Stage file">+</button> : <button onClick={() => void unstage(file.path)} title="Unstage file">−</button>}</span></div>) : <div className="empty-panel"><span>Working tree clean.</span></div>}</div><pre className="git-diff">{diff || "No unstaged diff."}</pre></>}</section>;
}

function EditorArea({ onSave, onRun, onCloseTab = (path) => useMantisStore.getState().closeTab(path), isRunning }: { onSave: () => Promise<void>; onRun: () => Promise<void>; onCloseTab?: (path: string) => void; isRunning: boolean }) {
  const { tabs, activePath, updateTab, editorFontSize, wordWrap } = useMantisStore(); const active = tabs.find((tab) => tab.path === activePath);
  const basenameCounts = tabs.reduce<Record<string, number>>((counts, tab) => { const name = tab.path.split("/").pop() ?? tab.path; counts[name] = (counts[name] ?? 0) + 1; return counts; }, {});
  const tabLabel = (path: string) => { const name = path.split("/").pop() ?? path; if ((basenameCounts[name] ?? 0) < 2) return name; const parts = path.split("/"); return `${parts.at(-2) ?? ""}/${name}`; };
  const isPreview = active?.kind === "image" || active?.kind === "binary";
  return <section className="editor-area"><div className="tabs-bar">{tabs.map((tab) => <div key={tab.path} className={`editor-tab ${tab.path === activePath ? "active" : ""}`}><button title={tab.path} onClick={() => useMantisStore.setState({ activePath: tab.path })}>{tabLabel(tab.path)}{tab.dirty ? <span className="dirty-dot" /> : null}</button><button className="tab-close" onClick={() => onCloseTab(tab.path)}><X size={13} /></button></div>)}<div className="tabs-spacer" /><button className="run-button" onClick={() => void onRun()} disabled={!active || isRunning || ![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))} title="Run Python or JavaScript files only"><Play size={15} />{isRunning ? "Running" : "Run"}</button><button className="save-button" onClick={() => void onSave()} disabled={!active?.dirty || isPreview} title="Save file"><Save size={15} /></button></div>{active && active.kind === "image" && active.previewUrl ? <div className="file-preview image-preview"><img src={active.previewUrl} alt={active.path} /></div> : active && active.kind === "binary" ? <div className="file-preview binary-preview"><FileText size={30} /><strong>{active.path}</strong><p>{active.previewMessage ?? "This binary file cannot be rendered in the editor."}</p></div> : active ? <Editor height="100%" theme="vs" path={active.path} language={active.language} value={active.content} onChange={(value) => updateTab(active.path, value ?? "")} options={{ minimap: { enabled: false }, fontSize: editorFontSize, padding: { top: 16 }, smoothScrolling: true, automaticLayout: true, wordWrap, lineNumbers: "on", renderLineHighlight: "line" }} /> : <Welcome />}</section>;
}

function Welcome() { return <div className="welcome"><MantisMark /><h1>Build with clarity.</h1><p>Open a project folder to start editing, searching, and asking Mantis about your code.</p><div className="welcome-grid"><div><ShieldCheck size={17} /><span>Workspace-scoped context</span></div><div><Bot size={17} /><span>GPT-OSS 20B assistant</span></div><div><SquareTerminal size={17} /><span>Controlled tools</span></div></div></div>; }

function EditReview({ proposal, tabs, onApply, onReject, onUndo }: { proposal: ChangeSet; tabs: { path: string; content: string }[]; onApply: (path?: string) => Promise<void>; onReject: (path?: string) => Promise<void>; onUndo: () => Promise<void> }) {
  return <section className="edit-review"><div className="edit-review-header"><strong>{proposal.summary}</strong><span>{proposal.status}</span></div>{proposal.changes.map((change) => { const original = tabs.find((tab) => tab.path === change.path)?.content ?? ""; return <article className="change-card" key={change.path}><div className="change-card-title"><span>{change.path}</span><span>{change.change_type}</span></div>{change.validation_errors.length ? <p className="error-text">{change.validation_errors.join("; ")}</p> : <DiffEditor height="180px" language="plaintext" original={original} modified={change.proposed_content} theme="vs" options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on" }} />}{change.status === "pending" && !change.validation_errors.length ? <div className="change-actions"><button onClick={() => void onApply(change.path)}>Accept</button><button onClick={() => void onReject(change.path)}>Reject</button></div> : <span className="change-status">{change.status}</span>}</article>; })}<div className="edit-review-footer"><button onClick={() => void onApply()} disabled={proposal.status === "applied"}>Accept all</button><button onClick={() => void onReject()} disabled={proposal.status === "rejected"}>Reject all</button>{proposal.checkpoint_id && proposal.status === "applied" && <button onClick={() => void onUndo()}>Undo AI changes</button>}</div></section>;
}

function AssistantPanel() {
  const { mode, setMode, messages, addMessage, clearMessages, workspaceId, activePath, tabs } = useMantisStore(); const [input, setInput] = useState(""); const [busy, setBusy] = useState(false); const [proposal, setProposal] = useState<ChangeSet | null>(null); const active = tabs.find((tab) => tab.path === activePath);
  const send = async () => { if (!input.trim() || busy) return; const task = input.trim(); setInput(""); setBusy(true); addMessage({ id: crypto.randomUUID(), role: "user", content: task }); try { const taskId = crypto.randomUUID(); if (mode === "edit") { if (!workspaceId) throw new Error("Open a workspace before requesting an edit proposal."); const result = await api.proposeEdit({ task_id: taskId, workspace_id: workspaceId, task, current_file: active?.path, context_refs: active ? [`@file:${active.path}`] : [] }); setProposal(result); addMessage({ id: taskId, role: "assistant", content: `Proposed ${result.changes.length} change(s): ${result.summary}`, model: result.model_used, latencyMs: result.latency_ms }); } else if (mode === "agent") { throw new Error("Agent Mode is not available until its approval workflow is complete."); } else { const result = await api.chat({ task_id: taskId, task, mode, workspace_id: workspaceId ?? undefined, current_file: active?.path, context_refs: active ? [`@file:${active.path}`] : [] }); addMessage({ id: result.task_id, role: "assistant", content: result.answer, contextFiles: result.context_files, model: result.model_used, latencyMs: result.latency_ms }); } } catch (reason) { addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Request failed: ${reason.message}` : "Request failed." }); } finally { setBusy(false); } };
  const applyProposal = async (path?: string) => { if (!proposal) return; try { setProposal(await api.applyEdit(proposal.task_id, path ? [path] : [])); } catch (reason) { addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Apply failed: ${reason.message}` : "Apply failed." }); } };
  const rejectProposal = async (path?: string) => { if (!proposal) return; setProposal(await api.rejectEdit(proposal.task_id, path ? [path] : [])); };
  const undoProposal = async () => { if (!proposal) return; await api.undoEdit(proposal.task_id); setProposal(null); };
  if (mode === "edit") return <EditModePanel />;
  if (mode === "agent") return <AgentModePanel />;
  return <aside className="assistant-panel"><div className="assistant-header"><div><span className="eyebrow">MANTIS ASSISTANT</span><strong>Development Agent A06</strong></div><button onClick={clearMessages} disabled={!messages.length} title="Clear conversation"><RefreshCw size={14} /></button></div><div className="mode-tabs">{(["ask", "plan", "edit", "agent"] as MantisMode[]).map((item) => <button key={item} className={mode === item ? "active" : ""} disabled={item === "edit" || item === "agent"} onClick={() => setMode(item)}>{item}{(item === "edit" || item === "agent") && <small>soon</small>}</button>)}</div><div className="chat-history">{messages.length === 0 ? <div className="assistant-empty"><Bot size={26} /><p>Ask about the active file or plan your next change.</p><span>Read-only context is shown before each request.</span></div> : messages.map((message) => <article key={message.id} className={`chat-message ${message.role}`}><div className="message-label">{message.role === "user" ? "You" : "Mantis"}</div><div className="message-content">{message.content}</div>{message.contextFiles?.length ? <div className="context-chips">{message.contextFiles.map((file) => <span key={file}>@{file}</span>)}</div> : null}{message.model && <div className="message-meta">{message.model} · {Math.round(message.latencyMs ?? 0)} ms</div>}</article>)}</div><div className="chat-composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) void send(); }} placeholder={mode === "plan" ? "Describe the feature to plan..." : "Ask about your code..."} disabled={busy} /><div className="composer-footer"><span>{busy ? "Thinking…" : "Ctrl + Enter to send"}</span><button onClick={() => void send()} disabled={!input.trim() || busy} title="Send"><Send size={16} /></button></div></div><div className="assistant-status"><span className="status-dot online" />GPT-OSS 20B · Groq · Ask/Plan only</div></aside>;
}

function TerminalPanel({ output, workspaceId }: { output: string; workspaceId: string | null }) {
  const terminalRef = useRef<HTMLDivElement>(null);
  const terminalInstance = useRef<Terminal | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  useEffect(() => {
    if (!terminalRef.current) return;
    const terminal = new Terminal({ theme: { background: "#fbfcfa", foreground: "#334155", cursor: "#2f8f5b", selectionBackground: "#dcefe2" }, fontSize: 12, disableStdin: false, convertEol: true });
    terminal.open(terminalRef.current);
    terminalInstance.current = terminal;
    terminal.onData((data) => { if (socketRef.current?.readyState === WebSocket.OPEN) socketRef.current.send(JSON.stringify({ type: "input", data })); });
    return () => { socketRef.current?.close(); terminal.dispose(); terminalInstance.current = null; socketRef.current = null; };
  }, []);
  useEffect(() => {
    const terminal = terminalInstance.current;
    if (!terminal) return;
    terminal.clear();
    terminal.writeln(output.replace(/\r?\n/g, "\r\n"));
    if (!workspaceId) return;
    const backend = import.meta.env.VITE_BACKEND_URL ?? "http://127.0.0.1:8001";
    const socketUrl = backend.replace(/^http/, "ws") + `/api/v1/development/workspaces/${workspaceId}/terminal`;
    const socket = new WebSocket(socketUrl);
    socketRef.current = socket;
    socket.onopen = () => terminal.writeln("\r\nMantis terminal connected.\r\n");
    socket.onmessage = (event) => { try { const message = JSON.parse(event.data) as { type: string; data?: string }; if (message.type === "output" && message.data) terminal.write(message.data); } catch { terminal.writeln("\r\n[terminal message error]"); } };
    socket.onerror = () => terminal.writeln("\r\n[terminal connection failed]");
    return () => { socket.close(); if (socketRef.current === socket) socketRef.current = null; };
  }, [workspaceId]);
  return <section className="terminal-panel"><div className="terminal-heading"><span><SquareTerminal size={14} />Terminal</span><span className="muted">Interactive PowerShell · user commands only</span></div><div ref={terminalRef} className="terminal-host" /></section>;
}

function SettingsPanel() { const { editorFontSize, setEditorFontSize, wordWrap, setWordWrap, showExcluded, setShowExcluded, workspaceId, setFiles } = useMantisStore(); const toggleExcluded = async (value: boolean) => { setShowExcluded(value); if (workspaceId) setFiles(await api.listFiles(workspaceId, value)); }; return <section className="side-panel settings-panel"><div className="panel-heading"><span>Settings</span></div><div className="settings-card"><span className="eyebrow">EDITOR</span><label className="settings-control">Font size<input type="number" min="10" max="24" value={editorFontSize} onChange={(event) => setEditorFontSize(Number(event.target.value))} /></label><label className="settings-control">Word wrap<select value={wordWrap} onChange={(event) => setWordWrap(event.target.value as "on" | "off")}><option value="on">On</option><option value="off">Off</option></select></label><label className="settings-control">Show excluded files<input type="checkbox" checked={showExcluded} onChange={(event) => void toggleExcluded(event.target.checked)} /></label></div><div className="settings-card"><span className="eyebrow">MODEL</span><strong>GPT-OSS 20B</strong><p>Groq · openai/gpt-oss-20b</p></div><div className="settings-card"><span className="eyebrow">SAFETY</span><p>Workspace-scoped context. User-run Python/JavaScript is time-limited and interactive shell commands remain user-only.</p></div></section>; }

function App() {
  const { theme, view, setView, workspaceId, workspaceName, activePath, tabs, setWorkspace, openTab, setFiles, clearWorkspace, closeTab, showExcluded, setTabLanguage, renameTabs, removeTabsUnder } = useMantisStore(); const [assistantOpen, setAssistantOpen] = useState(true); const [error, setError] = useState(""); const [isRunning, setIsRunning] = useState(false); const [runOutput, setRunOutput] = useState("Run a Python or JavaScript file to see output here."); const [connection, setConnection] = useState<"checking" | "online" | "offline">("checking"); const [recentWorkspaces, setRecentWorkspaces] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem("mantis-recent-workspaces") ?? "[]") as string[]; } catch { return []; } });
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => { let mounted = true; void api.testModel().then(() => { if (mounted) setConnection("online"); }).catch(() => { if (mounted) setConnection("offline"); }); return () => { mounted = false; }; }, []);
  const rememberWorkspace = (path: string) => { setRecentWorkspaces((current) => { const next = [path, ...current.filter((item) => item !== path)].slice(0, 8); localStorage.setItem("mantis-recent-workspaces", JSON.stringify(next)); return next; }); };
  const openWorkspace = async (requestedPath?: string) => { if (!requestedPath && !window.mantis) { setError("The native folder picker is available only in the Mantis desktop app. Run npm run desktop."); return; } const path = requestedPath ?? await window.mantis?.selectWorkspace(); if (!path?.trim()) { setError("Select a project folder to continue."); return; } try { setError(""); const workspace = await api.openWorkspace(path.trim(), showExcluded); setWorkspace(workspace.workspace_id, workspace.name, workspace.files); rememberWorkspace(path.trim()); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not open workspace"); } };
  const createFile = async (defaultPath = "main.py") => { if (!workspaceId) { setError("Open a workspace before creating a file."); return; } const path = window.prompt("New file path", defaultPath); if (!path?.trim()) return; try { setError(""); const file = await api.createFile(workspaceId, path.trim()); setFiles(await api.listFiles(workspaceId, showExcluded)); openTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not create file"); } };
  const openFile = async (path: string) => { if (!workspaceId) return; try { const preview = await api.previewFile(workspaceId, path); openTab({ path: preview.path, content: preview.content ?? "", language: preview.language || fileLanguage(preview.path), dirty: false, kind: preview.kind, previewUrl: preview.kind === "image" ? preview.content ?? undefined : undefined, previewMessage: preview.message ?? undefined }); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not read file"); } };
  const saveFile = async () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active || active.kind === "image" || active.kind === "binary") return; try { await api.saveFile(workspaceId, active.path, active.content); useMantisStore.setState((state) => ({ tabs: state.tabs.map((tab) => tab.path === active.path ? { ...tab, dirty: false } : tab) })); setFiles(await api.listFiles(workspaceId, showExcluded)); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not save file"); } };
  useEffect(() => { const onKeyDown = (event: KeyboardEvent) => { if (event.ctrlKey && event.key.toLowerCase() === "s") { event.preventDefault(); void saveFile(); } }; window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown); }, [activePath, tabs, workspaceId]);
  const closeEditorTab = (path: string) => { const tab = tabs.find((item) => item.path === path); if (tab?.dirty && !window.confirm(`Save changes to ${path} before closing?`)) return; closeTab(path); };
  const closeWorkspace = () => { if (tabs.some((tab) => tab.dirty) && !window.confirm("Unsaved changes will be discarded. Close this workspace?")) return; clearWorkspace(); };
  const newWindow = async () => { if (!window.mantis) { setError("New Window is available in the Mantis desktop app."); return; } await window.mantis.newWindow(); };
  const runCode = async () => { const active = tabs.find((tab) => tab.path === activePath); if (!workspaceId || !active) { setError("Open a workspace and file before running code."); return; } if (![".py", ".js", ".mjs", ".cjs"].some((suffix) => active.path.toLowerCase().endsWith(suffix))) { setError("Run is available for Python and JavaScript files only. TypeScript, HTML and stylesheets are not executed as JavaScript."); return; } setIsRunning(true); setRunOutput(`Running ${active.path}...`); try { const result = await api.runCode(workspaceId, active.path, active.content); setRunOutput(`[${result.status}] ${active.path} · ${result.duration_ms} ms\n\n${result.output}`); } catch (reason) { const message = reason instanceof Error ? reason.message : "Could not run code"; setError(message); setRunOutput(`[error]\n\n${message}`); } finally { setIsRunning(false); } };
  const connectionLabel = connection === "online" ? "GPT-OSS 20B online" : connection === "checking" ? "Checking GPT-OSS 20B" : "GPT-OSS 20B unavailable";
  const activeTab = tabs.find((tab) => tab.path === activePath);
  const languageOptions = ["plaintext", "python", "javascript", "typescript", "html", "css", "scss", "json", "yaml", "xml", "markdown", "sql", "java", "kotlin", "cpp", "c", "powershell"];
  return <div className="app-shell"><ActivityBar view={view} setView={setView} assistantOpen={assistantOpen} setAssistantOpen={setAssistantOpen} /><header className="titlebar"><div className="titlebar-brand"><FileMenu onOpenWorkspace={() => void openWorkspace()} onNewFile={() => void createFile()} onNewTextFile={() => void createFile("untitled.txt")} onNewWindow={() => void newWindow()} onOpenRecent={(path) => void openWorkspace(path)} recentWorkspaces={recentWorkspaces} onCloseWorkspace={closeWorkspace} canClose={Boolean(workspaceId)} /><MantisMark /><span className="titlebar-separator">/</span><span className="workspace-title">{workspaceName ?? "No workspace"}</span></div><div className="titlebar-actions"><span className="connection-pill"><span className={`status-dot ${connection === "online" ? "online" : connection === "checking" ? "checking" : "offline"}`} />{connectionLabel}</span><button onClick={() => setAssistantOpen(!assistantOpen)} title="Toggle Mantis AI"><PanelRight size={16} /></button><button onClick={closeWorkspace} disabled={!workspaceId} title="Close workspace"><X size={16} /></button></div></header><main className={`workspace-layout ${assistantOpen ? "assistant-visible" : ""}`}><div className="left-pane">{view === "explorer" && <ExplorerPanel onOpen={(path) => void openFile(path)} onWorkspace={() => void openWorkspace()} onNewFile={() => void createFile()} onRename={renameTabs} onDelete={removeTabsUnder} />}{view === "search" && <SearchPanel onOpen={(path) => void openFile(path)} />}{view === "source-control" && <GitPanel onOpen={(path) => void openFile(path)} />}{view === "settings" && <SettingsPanel />}{view === "assistant" && <div className="side-panel assistant-shortcut"><Bot size={24} /><p>Mantis AI is docked on the right side of the editor.</p></div>}</div><EditorArea onSave={saveFile} onRun={runCode} onCloseTab={closeEditorTab} isRunning={isRunning} /><TerminalPanel output={runOutput} workspaceId={workspaceId} />{assistantOpen && <AssistantPanel />}</main><footer className="statusbar"><span><GitBranch size={13} />aniruddh</span><span>{workspaceId ? `Workspace: ${workspaceName}` : "No workspace selected"}</span><span className="statusbar-spacer" />{activeTab && <label className="status-language">Language<select value={activeTab.language} onChange={(event) => setTabLanguage(activeTab.path, event.target.value)}>{languageOptions.map((language) => <option key={language} value={language}>{language}</option>)}</select></label>}{error && <span className="status-error">{error}<button onClick={() => setError("")}><X size={12} /></button></span>}<span><ShieldCheck size={13} />Local safety boundary</span><span>UTF-8</span></footer></div>;
}

export default App;
