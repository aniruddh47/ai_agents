import { useEffect, useMemo, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Clipboard, FileClock, FolderPlus, HelpCircle, Maximize2, RotateCcw, TerminalSquare, Wrench } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import { fileLanguage } from "../utils/fileLanguage";
import type { DependencyManifest, HistoryRecord, ProjectTemplate, TodoItem } from "../types/models";
import { APP_NAME } from "../brand";

type Section = "templates" | "dependencies" | "todos" | "history" | "compare" | "help";

export function ProductivityPanel() {
  const { workspaceId, files, activePath, tabs, setFiles, showExcluded } = useMantisStore();
  const [section, setSection] = useState<Section>("templates");
  const [templates, setTemplates] = useState<ProjectTemplate[]>([]);
  const [dependencies, setDependencies] = useState<DependencyManifest[]>([]);
  const [todos, setTodos] = useState<TodoItem[]>([]);
  const [history, setHistory] = useState<HistoryRecord[]>([]);
  const [diagnostics, setDiagnostics] = useState<Array<{ created_at: string; level: string; message: string }>>([]);
  const [firstCompare, setFirstCompare] = useState("");
  const [secondCompare, setSecondCompare] = useState("");
  const [compareContents, setCompareContents] = useState<[string, string]>(["", ""]);
  const [message, setMessage] = useState("");
  const textFiles = useMemo(() => files.filter((file) => file.kind === "file" && file.size < 2_000_000).map((file) => file.path), [files]);

  const refresh = async () => {
    if (!workspaceId) return;
    const [nextTodos, nextDeps, nextHistory] = await Promise.all([api.todos(workspaceId), api.dependencies(workspaceId), api.history(workspaceId, activePath ?? undefined)]);
    setTodos(nextTodos); setDependencies(nextDeps); setHistory(nextHistory);
    setFiles(await api.listFiles(workspaceId, showExcluded));
  };

  useEffect(() => { void api.templates().then(setTemplates).catch(() => setMessage("Templates are unavailable.")); }, []);
  useEffect(() => { void refresh().catch(() => setMessage("Could not load workspace productivity data.")); }, [workspaceId, activePath]);

  const openFile = async (path: string) => {
    if (!workspaceId) return;
    try {
      const preview = await api.previewFile(workspaceId, path);
      useMantisStore.getState().openTab({ path: preview.path, content: preview.content ?? "", language: preview.language || fileLanguage(path), dirty: false, kind: preview.kind });
    } catch { setMessage(`Could not open ${path}.`); }
  };

  const createTemplate = async (template: ProjectTemplate) => {
    if (!workspaceId) { setMessage("Open a workspace first."); return; }
    const target = window.prompt(`Create ${template.name} in the current workspace`, template.id);
    if (!target?.trim()) return;
    try { const result = await api.createTemplate(workspaceId, template.id, target.trim()); setMessage(`Created ${result.files.length} files in ${result.target_path}.`); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Template creation failed."); }
  };

  const compare = async () => {
    if (!workspaceId || !firstCompare || !secondCompare || firstCompare === secondCompare) return;
    try { const [left, right] = await Promise.all([api.readFile(workspaceId, firstCompare), api.readFile(workspaceId, secondCompare)]); setCompareContents([left.content, right.content]); }
    catch { setMessage("Could not compare the selected files."); }
  };

  const restore = async (record: HistoryRecord) => {
    if (!workspaceId || !window.confirm(`Restore ${record.path} from ${new Date(record.created_at).toLocaleString()}?`)) return;
    try { await api.restoreHistory(workspaceId, record.version_id); await useMantisStore.getState().refreshTab(record.path); setMessage(`Restored ${record.path}.`); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Restore failed."); }
  };

  const toggleZen = () => { document.documentElement.dataset.zen = document.documentElement.dataset.zen === "true" ? "false" : "true"; };
  const toggleFullscreen = async () => { if (document.fullscreenElement) await document.exitFullscreen(); else await document.documentElement.requestFullscreen?.(); };

  return <section className="side-panel productivity-panel" aria-label="Productivity tools">
    <div className="panel-heading"><span>Productivity</span><div className="panel-actions"><button aria-label="Toggle Zen mode" title="Toggle Zen mode" onClick={toggleZen}><Maximize2 size={14} /></button><button aria-label="Toggle fullscreen" title="Toggle fullscreen" onClick={() => void toggleFullscreen()}><Maximize2 size={14} /></button></div></div>
    <div className="productivity-tabs" role="tablist">{(["templates", "dependencies", "todos", "history", "compare", "help"] as Section[]).map((item) => <button key={item} role="tab" aria-selected={section === item} className={section === item ? "active" : ""} onClick={() => setSection(item)}>{item}</button>)}</div>
    {message && <div className="settings-result" role="status">{message}</div>}
    <div className="productivity-content">
      {section === "templates" && <><span className="eyebrow">NEW PROJECT</span>{!workspaceId && <p className="empty-panel">Open a destination workspace first.</p>}{templates.map((template) => <article className="productivity-card" key={template.id}><strong>{template.name}</strong><p>{template.description}</p><button onClick={() => void createTemplate(template)} disabled={!workspaceId}><FolderPlus size={13} />Create project</button></article>)}</>}
      {section === "dependencies" && <><span className="eyebrow">DEPENDENCIES</span>{dependencies.length === 0 ? <p className="empty-panel">No supported manifest found.</p> : dependencies.map((manifest) => <article className="productivity-card" key={manifest.manifest}><strong>{manifest.manifest}</strong><p>{manifest.dependencies.length} dependencies · outdated status: {manifest.outdated_status}</p><code>{manifest.install_command.join(" ")}</code><button onClick={() => void navigator.clipboard?.writeText(manifest.install_command.join(" "))}><Clipboard size={13} />Copy approved install command</button></article>)}</>}
      {section === "todos" && <><span className="eyebrow">TODO / FIXME</span>{todos.length === 0 ? <p className="empty-panel">No TODO or FIXME markers found.</p> : todos.map((todo) => <button className="productivity-row" key={`${todo.path}:${todo.line}`} onClick={() => void openFile(todo.path)}><span>{todo.kind}</span><strong>{todo.path}:{todo.line}</strong><small>{todo.text}</small></button>)}</>}
      {section === "history" && <><span className="eyebrow">LOCAL HISTORY</span>{history.length === 0 ? <p className="empty-panel">Save a file to create a local version.</p> : history.map((record) => <article className="productivity-row" key={record.version_id}><FileClock size={14} /><strong>{record.path}</strong><small>{new Date(record.created_at).toLocaleString()}</small><button aria-label={`Restore ${record.path}`} onClick={() => void restore(record)}><RotateCcw size={13} /></button></article>)}</>}
      {section === "compare" && <><span className="eyebrow">COMPARE FILES</span><select aria-label="First file" value={firstCompare} onChange={(event) => setFirstCompare(event.target.value)}><option value="">Select first file</option>{textFiles.map((path) => <option key={path}>{path}</option>)}</select><select aria-label="Second file" value={secondCompare} onChange={(event) => setSecondCompare(event.target.value)}><option value="">Select second file</option>{textFiles.map((path) => <option key={path}>{path}</option>)}</select><button onClick={() => void compare()} disabled={!firstCompare || !secondCompare}><Wrench size={13} />Compare</button>{firstCompare && secondCompare && <DiffEditor key={`${firstCompare}:${secondCompare}`} height="260px" original={compareContents[0]} modified={compareContents[1]} language={fileLanguage(secondCompare)} theme="vs" keepCurrentOriginalModel={false} keepCurrentModifiedModel={false} options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8, useShadows: false } }} />}</>}
      {section === "help" && <><span className="eyebrow">Help and diagnostics</span><article className="productivity-card"><strong><HelpCircle size={14} /> {APP_NAME}</strong><p>Version 0.1.0 · Provider and model are selected by the backend. Auto-update is disabled by design.</p><p>Keyboard: Ctrl+P Quick Open · Ctrl+Shift+P Command Palette · Ctrl+S Save · Ctrl+` Terminal.</p><button onClick={() => void api.diagnostics().then(setDiagnostics)}><TerminalSquare size={13} />Load redacted diagnostics</button></article>{diagnostics.map((entry, index) => <pre className="diagnostic-line" key={`${entry.created_at}-${index}`}>{entry.created_at} [{entry.level}] {entry.message}</pre>)}</>}
    </div>
  </section>;
}
