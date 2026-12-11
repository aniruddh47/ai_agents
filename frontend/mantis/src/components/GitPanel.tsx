import { useEffect, useMemo, useState } from "react";
import { Download, GitBranch, GitMerge, History, Minus, Plus, RefreshCw, RotateCcw, Trash2, Upload } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { GitFileStatus, GitStatus } from "../types/models";
import { groupGitFiles } from "../utils/gitStatus";

type DiffScope = "working" | "staged" | "head";

export function GitPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const gitRefreshToken = useMantisStore((state) => state.gitRefreshToken);
  const refreshGit = useMantisStore((state) => state.refreshGit);
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [diff, setDiff] = useState("");
  const [scope, setScope] = useState<DiffScope>("working");
  const [selectedPath, setSelectedPath] = useState<string | undefined>();
  const [message, setMessage] = useState("");
  const [branches, setBranches] = useState<Array<{ name: string; current: boolean }>>([]);
  const [history, setHistory] = useState<Array<{ hash: string; short_hash?: string; date: string; message: string }>>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = async () => {
    if (!workspaceId) return;
    try {
      setError("");
      const next = await api.gitStatus(workspaceId);
      setStatus(next);
      setDiff((await api.gitDiff(workspaceId, selectedPath, scope)).diff);
      if (next.is_repository) {
        setBranches((await api.gitBranches(workspaceId)).branches);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Git status failed");
    }
  };

  useEffect(() => { void refresh(); }, [workspaceId, gitRefreshToken, scope, selectedPath]);

  const run = async (operation: () => Promise<unknown>, success?: string) => {
    try {
      setBusy(true);
      setError("");
      await operation();
      setNotice(success ?? "Git operation completed.");
      refreshGit();
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Git operation failed");
    } finally {
      setBusy(false);
    }
  };

  const fileRows = useMemo(() => groupGitFiles(status), [status]);

  const openDiff = (path: string) => {
    setSelectedPath(path);
    onOpen(path);
  };

  const commit = () => {
    if (!workspaceId || !message.trim()) return;
    void run(() => api.gitCommit(workspaceId, message), "Commit created.").then(() => setMessage(""));
  };

  const loadHistory = async () => {
    if (!workspaceId) return;
    try { setHistory(await api.gitHistory(workspaceId)); } catch (reason) { setError(reason instanceof Error ? reason.message : "History failed"); }
  };

  const createBranch = () => {
    if (!workspaceId) return;
    const name = window.prompt("New branch name");
    if (name?.trim()) void run(() => api.gitCreateBranch(workspaceId, name.trim()), "Branch created.");
  };

  const group = (title: string, rows: GitFileStatus[], action: "stage" | "unstage" | "discard") => rows.length ? <div className="git-group"><div className="git-group-heading"><span>{title} <small>{rows.length}</small></span></div>{rows.map((file) => <div className="git-file-row" key={`${title}:${file.path}`}><button onClick={() => openDiff(file.path)} title="Open file and show diff"><span className="git-badge">{file.conflict ? "!" : file.index !== " " ? file.index : file.worktree}</span>{file.path}</button><span className="git-actions">{action === "stage" && <button data-testid="stage-file" disabled={busy} onClick={() => workspaceId && void run(() => api.gitStage(workspaceId, [file.path]), "File staged.")} title="Stage file"><Plus size={13} /></button>}{action === "unstage" && <button disabled={busy} onClick={() => workspaceId && void run(() => api.gitUnstage(workspaceId, [file.path]), "File unstaged.")} title="Unstage file"><Minus size={13} /></button>}{action === "discard" && <button disabled={busy} onClick={() => workspaceId && window.confirm(`Discard changes to ${file.path}? A checkpoint will be created.`) && void run(() => api.gitDiscard(workspaceId, [file.path]), "Changes discarded.")} title="Discard with checkpoint"><Trash2 size={13} /></button>}</span></div>)}</div> : null;

  if (!workspaceId) return <section className="side-panel git-panel"><div className="empty-panel"><GitBranch size={24} /><span>Open a workspace to inspect Git.</span></div></section>;
  if (error && !status) return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div><p className="error-text">{error}</p></section>;
  if (status && !status.is_repository) return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div><div className="empty-panel"><GitBranch size={24} /><span>This workspace is not a Git repository.</span><button onClick={() => void run(() => api.gitInit(workspaceId), "Repository initialized.")}>Initialize repository</button></div></section>;

  return <section className="side-panel git-panel">
    <div className="panel-heading"><span>Source control</span><div className="panel-actions"><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button><button onClick={createBranch} title="Create branch"><Plus size={14} /></button></div></div>
    <div className="git-toolbar"><GitBranch size={14} /><select value={status?.branch ?? ""} onChange={(event) => workspaceId && void run(() => api.gitCheckout(workspaceId, event.target.value), "Branch switched.")} aria-label="Current branch">{branches.map((branch) => <option key={branch.name} value={branch.name}>{branch.name}</option>)}</select><span className="git-sync">↑{status?.ahead ?? 0} ↓{status?.behind ?? 0}</span></div>
    {error && <p className="error-text">{error}</p>}{notice && <p className="settings-result">{notice}</p>}
    <div className="git-actions-bar"><button disabled={busy} onClick={() => workspaceId && void run(() => api.gitStageAll(workspaceId), "All changes staged.")}><Plus size={12} />Stage all</button><button disabled={busy} onClick={() => workspaceId && void run(() => api.gitUnstageAll(workspaceId), "All changes unstaged.")}><Minus size={12} />Unstage all</button><button disabled={busy} onClick={() => workspaceId && void run(() => api.gitStash(workspaceId, "push"), "Stash created.")}><Download size={12} />Stash</button></div>
    {group("Staged Changes", fileRows.staged, "unstage")}{group("Changes", fileRows.changes, "stage")}{group("Untracked", fileRows.untracked, "stage")}{group("Conflicts", fileRows.conflicts, "discard")}
    <div className="git-commit-box"><textarea value={message} onChange={(event) => setMessage(event.target.value)} placeholder="Commit message" aria-label="Commit message" /><button onClick={commit} disabled={busy || !message.trim()}><Upload size={13} />Commit</button></div>
    <div className="git-diff-toolbar"><label>Diff <select value={scope} onChange={(event) => setScope(event.target.value as DiffScope)}><option value="working">Working tree</option><option value="staged">Index</option><option value="head">HEAD</option></select></label><pre className="git-diff">{diff || "No diff for this selection."}</pre></div>
    <div className="git-history"><button className="git-history-toggle" onClick={() => void loadHistory()}><History size={13} />Load history</button>{history.map((commit) => <button className="git-commit-row" key={commit.hash} onClick={() => workspaceId && void api.gitShowCommit(workspaceId, commit.hash).then((result) => setDiff(result.output)).catch((reason) => setError(reason instanceof Error ? reason.message : "Commit details failed"))}><strong>{commit.short_hash ?? commit.hash.slice(0, 8)}</strong><span>{commit.message}</span><small>{commit.date}</small></button>)}</div>
    <div className="git-advanced-actions"><button onClick={createBranch}><GitBranch size={12} />New branch</button><button onClick={() => { const branch = window.prompt("Merge branch"); if (branch && workspaceId) void run(() => api.gitMerge(workspaceId, branch), "Merge completed."); }}><GitMerge size={12} />Merge</button><button onClick={() => { const branch = window.prompt("Rebase onto branch"); if (branch && workspaceId) void run(() => api.gitRebase(workspaceId, branch), "Rebase completed."); }}><RotateCcw size={12} />Rebase</button></div>
  </section>;
}
