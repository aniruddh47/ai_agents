import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, Atom, BookOpen, Braces, Bug, Check, CheckCircle2, ChevronDown, CircleAlert, Code2, Container, Database, FileCode, FileCode2, FileText, Globe, Gauge, GitBranch, GitCompareArrows, GitMerge, GitPullRequest, Github, History, LayoutGrid, LoaderCircle, Package, PanelsTopLeft, Rocket, ScanEye, Search, Settings2, ShieldAlert, ShieldCheck, Sparkles, TestTube, Trash2, X } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { activeExtensionProfile, api, createExtensionProfile, extensionsApi, githubApi, listExtensionProfiles, selectExtensionProfile, type ExtensionEntry, type ExtensionProfile, type ExtensionScope } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import { MarkdownMessage } from "./MarkdownMessage";

type Section = "Installed" | "Marketplace" | "Recommended" | "Updates" | "Categories";
const sections: Section[] = ["Installed", "Marketplace", "Recommended", "Updates", "Categories"];
const categoryOrder = ["Programming", "Productivity", "GitHub", "AI", "Database and DevOps", "Advanced Development", "Security", "Automation and DevOps", "Advanced AI Agent", "Collaboration"];
const recommended = new Set(["python-support", "json-formatter", "git-diff-viewer", "ai-code-reviewer", "error-detector"]);
const icons: Record<string, LucideIcon> = { Code2, Braces, FileCode2, Atom, PanelsTopLeft, Database, Sparkles, ShieldAlert, CircleAlert, FileText, Globe, Github, GitBranch, History, GitPullRequest, GitCompareArrows, GitMerge, ScanEye, Bug, BookOpen, TestTube, Gauge, FileCode, ShieldCheck, Activity, Container, Rocket, NotebookPen: FileText, ChartNoAxesCombined: Gauge, PackageSearch: Package, SearchCode: Search, KeyRound: ShieldCheck, Scale: FileText, ListTodo: CheckCircle2, Workflow: Activity, SlidersHorizontal: Settings2, ScrollText: FileText, Cable: Globe, Network: Github, PlugZap: Globe, Brain: BookOpen, BadgeCheck: CheckCircle2, UsersRound: Github, MessageSquareCode: FileText, Kanban: LayoutGrid, SquareTerminal: Container };
const runnable = new Set(["json-formatter", "markdown-preview", "rest-api-tester", "docker-manager", "ai-code-reviewer", "ai-bug-detector", "ai-code-explainer", "ai-test-generator", "ai-code-optimizer", "ai-documentation-generator", "ai-security-scanner", "deployment-assistant", "jupyter-notebook-support", "code-coverage-analyzer", "performance-profiler", "dependency-manager", "advanced-code-search", "secrets-detector", "license-compliance-checker", "dependency-vulnerability-checker", "code-quality-dashboard", "permission-auditor", "task-runner", "cicd-pipeline-manager", "github-actions-builder", "environment-manager", "log-viewer", "multi-agent-orchestrator", "visual-workflow-builder", "project-memory", "human-approval-manager", "project-activity-feed", "team-task-board", "code-review-comments"]);
const workspaceRunnable = new Set(["jupyter-notebook-support", "code-coverage-analyzer", "dependency-manager", "advanced-code-search", "secrets-detector", "license-compliance-checker", "dependency-vulnerability-checker", "code-quality-dashboard", "permission-auditor", "task-runner", "cicd-pipeline-manager", "github-actions-builder", "environment-manager", "log-viewer", "team-task-board"]);

export function ExtensionsPanel() {
  const workspacePath = useMantisStore((state) => state.workspacePath);
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const [section, setSection] = useState<Section>("Marketplace");
  const [scope, setScope] = useState<ExtensionScope>("user");
  const [profiles, setProfiles] = useState<ExtensionProfile[]>(() => listExtensionProfiles());
  const [profileId, setProfileId] = useState(() => activeExtensionProfile());
  const [profileRevision, setProfileRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("all");
  const [sort, setSort] = useState("popular");
  const [items, setItems] = useState<ExtensionEntry[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [configuration, setConfiguration] = useState<Record<string, unknown>>({});
  const [showSettings, setShowSettings] = useState(false);
  const [result, setResult] = useState("");
  const [runLogs, setRunLogs] = useState<Array<{ status: "success" | "error"; message: string; created_at: string }>>([]);

  const reload = useCallback(async () => {
    try {
      setError("");
      const next = await extensionsApi.catalog({ scope, workspacePath: scope === "workspace" ? workspacePath ?? undefined : undefined, query, category, sort });
      setItems(next);
      setSelectedId((current) => current && next.some((item) => item.id === current) ? current : next[0]?.id ?? null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load extensions.");
    }
  }, [scope, workspacePath, query, category, sort, profileRevision]);
  useEffect(() => { void reload(); }, [reload]);

  const selected = items.find((item) => item.id === selectedId) ?? null;
  useEffect(() => { setConfiguration(selected?.configuration_values ?? {}); setResult(""); }, [selectedId, selected?.configuration_values]);
  useEffect(() => {
    if (!selectedId) { setRunLogs([]); return; }
    void extensionsApi.logs(selectedId, scope === "workspace" ? workspacePath ?? undefined : undefined).then(setRunLogs).catch(() => setRunLogs([]));
  }, [selectedId, scope, workspacePath, profileRevision]);
  const visible = useMemo(() => items.filter((item) => {
    if (section === "Installed") return item.installed;
    if (section === "Recommended") return recommended.has(item.id);
    if (section === "Updates") return item.has_update;
    return true;
  }), [items, section]);
  const mutate = async (id: string, operation: () => Promise<unknown>, message: string) => {
    setBusyId(id); setError(""); setNotice(""); setResult("");
    try { await operation(); setNotice(message); await reload(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Extension operation failed."); }
    finally { setBusyId(null); }
  };

  const actionRun = async (item: ExtensionEntry) => {
    let input: Record<string, unknown> = {};
    if (item.id === "markdown-preview") {
      const content = window.prompt("Paste Markdown to preview");
      if (content === null) return;
      setResult(content); setNotice("Markdown preview ready."); setError("");
      return;
    } else if (item.id === "json-formatter") {
      const content = window.prompt("Paste JSON to validate and format", "{}");
      if (content === null) return;
      input = { content };
    } else if (item.id === "rest-api-tester") {
      const url = window.prompt("Public HTTP/HTTPS URL to request (GET only)", String(configuration.base_url ?? ""));
      if (!url) return;
      input = { url, method: "GET" };
    } else if (item.id === "advanced-code-search") {
      const query = window.prompt("Text to search for (leave empty to list Python symbols)", "");
      if (query === null) return;
      input = { query, symbols: !query.trim() };
    } else if (item.id === "jupyter-notebook-support") {
      const path = window.prompt("Workspace-relative .ipynb path to inspect");
      if (!path) return;
      input = { path };
    } else if (item.id === "github-actions-builder") {
      const content = window.prompt("Paste GitHub Actions YAML to validate");
      if (!content) return;
      input = { content };
    } else if (item.id === "log-viewer") {
      const level = window.prompt("Optional log level filter (INFO, WARN, ERROR)", "");
      if (level === null) return;
      input = { level };
    } else if (item.id === "dependency-vulnerability-checker") {
      if (!window.confirm("pip-audit will contact public vulnerability advisory services to scan requirements.txt. Continue?")) return;
      input = { confirmed: true };
    } else if (item.id === "project-memory") {
      const note = window.prompt("Project note to save (stored in this extension profile)");
      if (!note?.trim()) return;
      input = { note };
    } else if (item.id === "visual-workflow-builder") {
      const raw = window.prompt("Workflow steps as a JSON array (validation only)", "[]");
      if (raw === null) return;
      try { input = { steps: JSON.parse(raw) }; } catch { setError("Workflow steps must be valid JSON."); return; }
    } else if (item.id === "human-approval-manager") {
      const decision = window.prompt("Record decision: approve, reject, or cancel", "approve");
      if (!decision || !["approve", "reject", "cancel"].includes(decision)) return;
      const summary = window.prompt("Operation or request summary", "");
      if (summary === null) return;
      input = { decision, summary };
    } else if (item.id === "performance-profiler" || item.id === "multi-agent-orchestrator") {
      const content = window.prompt(`Describe the task or paste code for ${item.name}`);
      if (!content?.trim()) return;
      if (!window.confirm("This sends the supplied text to the configured Mantis model. Continue?")) return;
      input = { content };
    } else if (item.id === "cicd-pipeline-manager") {
      const repository = window.prompt("GitHub repository (owner/name)");
      if (!repository) return;
      setBusyId(item.id); setError(""); setNotice(""); setResult("");
      try {
        const response = await githubApi.actions(repository);
        setResult(JSON.stringify(response, null, 2)); setNotice("GitHub Actions status loaded.");
      } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not load GitHub Actions."); }
      finally { setBusyId(null); }
      return;
    } else if (item.id === "code-review-comments") {
      const repository = window.prompt("GitHub repository (owner/name)");
      if (!repository) return;
      const pullNumber = Number(window.prompt("Pull request number"));
      if (!Number.isSafeInteger(pullNumber) || pullNumber < 1) return;
      const body = window.prompt("Review comment");
      if (!body?.trim() || !window.confirm(`Post this comment to ${repository} pull request #${pullNumber}?`)) return;
      setBusyId(item.id); setError(""); setNotice(""); setResult("");
      try {
        const response = await githubApi.commentPull(repository, pullNumber, body);
        setResult(JSON.stringify(response, null, 2)); setNotice("Pull request comment posted.");
      } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not post the review comment."); }
      finally { setBusyId(null); }
      return;
    } else if (item.id === "team-task-board") {
      if (!workspaceId) { setError("Open a workspace before viewing workspace tasks."); return; }
      setBusyId(item.id); setError(""); setNotice(""); setResult("");
      try { setResult(JSON.stringify(await api.todos(workspaceId), null, 2)); setNotice("Workspace TODO tasks loaded."); }
      catch (reason) { setError(reason instanceof Error ? reason.message : "Could not load workspace tasks."); }
      finally { setBusyId(null); }
      return;
    } else if (item.id !== "docker-manager" && !["code-coverage-analyzer", "dependency-manager", "secrets-detector", "license-compliance-checker", "dependency-vulnerability-checker", "code-quality-dashboard", "permission-auditor", "task-runner", "environment-manager", "project-activity-feed", "human-approval-manager"].includes(item.id)) {
      const content = window.prompt(`Paste code or project context for ${item.name}`);
      if (!content?.trim()) return;
      if (!window.confirm("This sends the supplied text to the model configured for Mantis. Continue?")) return;
      input = { content };
    }
    if (workspaceRunnable.has(item.id) && !workspacePath) { setError("Open a workspace before running this extension."); return; }
    if (item.id === "secrets-detector" && !window.confirm("Scan non-sensitive text files in the active workspace? Secret values will be masked.")) return;
    setBusyId(item.id); setError(""); setNotice(""); setResult("");
    try {
      const runScope = workspacePath ? "workspace" : scope;
      const response = await extensionsApi.run(item.id, input, runScope, workspacePath ?? undefined);
      setResult(typeof response.result === "string" ? response.result : JSON.stringify(response, null, 2));
      setNotice(`${item.name} completed.`);
      setRunLogs(await extensionsApi.logs(item.id, workspacePath ?? undefined));
    } catch (reason) { setError(reason instanceof Error ? reason.message : `${item.name} failed.`); setRunLogs(await extensionsApi.logs(item.id, workspacePath ?? undefined).catch(() => [])); }
    finally { setBusyId(null); }
  };

  const categories = section === "Categories";
  const switchProfile = (id: string) => {
    try { selectExtensionProfile(id); setProfileId(id); setProfileRevision((value) => value + 1); setNotice(""); setError(""); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not switch profile."); }
  };
  const newProfile = () => {
    const name = window.prompt("Name this local extension profile");
    if (!name?.trim()) return;
    try { const created = createExtensionProfile(name); setProfiles(listExtensionProfiles()); switchProfile(created.id); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not create profile."); }
  };
  return <section className="side-panel extensions-panel">
    <div className="panel-heading"><span>Extensions</span><span className="extensions-count">{items.filter((item) => item.installed).length} installed</span></div>
    <div className="extensions-profile"><label>Local profile<select aria-label="Local profile" value={profileId} onChange={(event) => switchProfile(event.target.value)}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name}</option>)}</select></label><button onClick={newProfile}>New</button></div>
    <nav className="extensions-sections" aria-label="Extension sections">{sections.map((item) => <button key={item} className={section === item ? "active" : ""} onClick={() => setSection(item)}>{item}{item === "Updates" && items.some((extension) => extension.has_update) ? <span className="extension-badge">{items.filter((extension) => extension.has_update).length}</span> : null}</button>)}</nav>
    <div className="extensions-toolbar">
      <label className="extensions-search"><Search size={14} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search extensions" /></label>
      <label className="extensions-scope">Install scope<select value={scope} onChange={(event) => setScope(event.target.value as ExtensionScope)}><option value="user">This profile</option><option value="workspace" disabled={!workspacePath}>This workspace</option></select></label>
      {!categories && <div className="extensions-filters"><select aria-label="Filter by category" value={category} onChange={(event) => setCategory(event.target.value)}><option value="all">All categories</option>{categoryOrder.map((item) => <option key={item}>{item}</option>)}</select><select aria-label="Sort extensions" value={sort} onChange={(event) => setSort(event.target.value)}><option value="popular">Curated</option><option value="name">Name</option><option value="category">Category</option></select></div>}
    </div>
    {scope === "workspace" && !workspacePath && <p className="extensions-message">Open a workspace to manage workspace-scoped extensions.</p>}
    {error && <p className="error-text extensions-message">{error}</p>}{notice && <p className="settings-result extensions-message">{notice}</p>}
    <div className="extensions-body">
      {categories ? <div className="extension-category-list">{categoryOrder.map((name) => <button key={name} onClick={() => { setCategory(name); setSection("Marketplace"); }}><LayoutGrid size={15} /><span>{name}</span><small>{items.filter((item) => item.category === name).length} extensions</small></button>)}</div> : <div className="extension-list" aria-label={`${section} extensions`}>
        {visible.map((item) => {
          const Icon = icons[item.icon] ?? Package;
          return <article key={item.id} className={`extension-card ${selectedId === item.id ? "selected" : ""}`} onClick={() => setSelectedId(item.id)}>
            <div className="extension-card-icon"><Icon size={18} /></div>
            <div className="extension-card-copy"><strong>{item.name}</strong><small>{item.publisher} · v{item.version} · {item.category}</small><p>{item.description}</p></div>
            {busyId === item.id ? <LoaderCircle className="spin" size={15} /> : item.installed ? <CheckCircle2 className={`extension-status ${item.enabled ? "enabled" : ""}`} size={15} aria-label={item.enabled ? "Enabled" : "Disabled"} /> : null}
          </article>;
        })}
        {!visible.length && <p className="extensions-message">{section === "Updates" ? "All installed extensions are up to date." : section === "Installed" ? "No extensions installed in this scope." : "No matching extensions."}</p>}
      </div>}
      {selected && <aside className="extension-details">
        <header><div className="extension-detail-title"><Package size={16} /><strong>{selected.name}</strong></div><button onClick={() => setSelectedId(null)} aria-label="Close extension details"><X size={14} /></button></header>
        <p>{selected.description}</p>
        <div className="extension-metadata"><span>Publisher <b>{selected.publisher}</b></span><span>Version <b>{selected.installed_version ?? selected.version}{selected.has_update ? ` → ${selected.version}` : ""}</b></span><span>Category <b>{selected.category}</b></span><span>Status <b>{selected.inherited ? (selected.enabled ? "Enabled from profile" : "Disabled in profile") : selected.installed ? selected.enabled ? "Enabled" : "Disabled" : "Not installed"}</b></span></div>
        <div className="extension-capabilities"><strong>Capabilities</strong>{selected.capabilities.map((capability) => <code key={capability}>{capability}</code>)}</div>
        {(selected.permissions?.length || selected.dependencies?.length) ? <details className="extension-permissions"><summary>Permissions and dependencies</summary>{selected.permissions?.map((permission) => <p key={permission}>Permission: {permission}</p>)}{selected.dependencies?.map((dependency) => <p key={dependency}>Dependency: {dependency}</p>)}</details> : null}
        <div className="extension-actions">
          {(!selected.installed || selected.inherited) ? <button className="extension-primary" disabled={busyId === selected.id || (scope === "workspace" && !workspacePath)} onClick={() => void mutate(selected.id, () => extensionsApi.install(selected.id, scope, scope === "workspace" ? workspacePath ?? undefined : undefined), `${selected.name} installed and activated.`)}><Package size={13} />{selected.inherited ? "Install workspace override" : "Install"}</button> : <>
            <button disabled={busyId === selected.id} onClick={() => void mutate(selected.id, () => extensionsApi.setEnabled(selected.id, !selected.enabled, scope, scope === "workspace" ? workspacePath ?? undefined : undefined), `${selected.name} ${selected.enabled ? "disabled" : "enabled"}.`)}>{selected.enabled ? <X size={13} /> : <Check size={13} />}{selected.enabled ? "Disable" : "Enable"}</button>
            {selected.has_update && <button disabled={busyId === selected.id} onClick={() => void mutate(selected.id, () => extensionsApi.update(selected.id, scope, scope === "workspace" ? workspacePath ?? undefined : undefined), `${selected.name} updated.`)}>Update</button>}
            {runnable.has(selected.id) && <button disabled={!selected.enabled || busyId === selected.id} onClick={() => void actionRun(selected)}><Activity size={13} />Run</button>}
            <button disabled={busyId === selected.id} onClick={() => { setShowSettings((value) => !value); setConfiguration(selected.configuration_values ?? {}); }}><Settings2 size={13} />Settings</button>
            <button className="extension-danger" disabled={busyId === selected.id} onClick={() => window.confirm(`Uninstall ${selected.name} from ${scope === "user" ? "this profile" : "this workspace"}?`) && void mutate(selected.id, () => extensionsApi.uninstall(selected.id, scope, scope === "workspace" ? workspacePath ?? undefined : undefined), `${selected.name} uninstalled.`)}><Trash2 size={13} />Uninstall</button>
          </>}
        </div>
        {showSettings && selected.installed && <form className="extension-settings" onSubmit={(event) => { event.preventDefault(); void mutate(selected.id, () => extensionsApi.configure(selected.id, configuration, scope, scope === "workspace" ? workspacePath ?? undefined : undefined), "Extension settings saved."); }}><strong>Extension settings</strong>{Object.entries(selected.configuration).map(([key, defaultValue]) => <label key={key}>{key}<input value={String(configuration[key] ?? defaultValue ?? "")} type={typeof defaultValue === "number" ? "number" : "text"} onChange={(event) => setConfiguration((current) => ({ ...current, [key]: typeof defaultValue === "number" ? Number(event.target.value) : typeof defaultValue === "boolean" ? event.target.value === "true" : event.target.value }))} /></label>)}<button className="extension-primary" type="submit" disabled={busyId === selected.id}>Save settings</button></form>}
        {result && (selected.id === "markdown-preview" ? <div className="extension-result markdown-preview-result"><MarkdownMessage content={result} /></div> : <pre className="extension-result">{result}</pre>)}
        {runLogs.length > 0 && <details className="extension-permissions"><summary>Recent run log ({runLogs.length})</summary>{runLogs.slice(0, 5).map((entry, index) => <p className={`extension-log ${entry.status}`} key={`${entry.created_at}:${index}`}>{entry.created_at} · {entry.status}: {entry.message}</p>)}</details>}
        <details className="extension-permissions"><summary><ChevronDown size={13} />Execution and privacy</summary><p>Marketplace entries are first-party integrations. No downloaded extension code is executed in the backend. AI actions send the text you provide to the configured model after confirmation. REST API Tester allows GET/HEAD to public network hosts only.</p></details>
      </aside>}
    </div>
  </section>;
}

