import { useCallback, useEffect, useMemo, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { ArrowDownToLine, ArrowUpFromLine, Check, ChevronDown, CircleAlert, Download, GitBranch, GitMerge, History, Minus, Plus, RefreshCw, RotateCcw, Tag, Trash2, Upload } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { GitCommit, GitFileStatus, GitStatus } from "../types/models";
import { fileLanguage } from "../utils/fileLanguage";
import { groupGitFiles } from "../utils/gitStatus";

type DiffScope = "working" | "staged" | "head";
type Branch = { name: string; current: boolean; remote?: boolean; upstream?: string };
type Stash = { ref: string; message: string };
type ConflictStages = { base: string | null; current: string | null; incoming: string | null };

export function GitPanel({ onOpen }: { onOpen: (path: string) => void }) {
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const workspaceName = useMantisStore((state) => state.workspaceName);
  const gitRefreshToken = useMantisStore((state) => state.gitRefreshToken);
  const refreshGit = useMantisStore((state) => state.refreshGit);
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [remotes, setRemotes] = useState<Array<{ name: string; fetch_url: string; push_url: string }>>([]);
  const [remoteName, setRemoteName] = useState("origin");
  const [remoteBranch, setRemoteBranch] = useState("");
  const [tags, setTags] = useState<Array<{ name: string; date: string; message: string }>>([]);
  const [stashes, setStashes] = useState<Stash[]>([]);
  const [history, setHistory] = useState<GitCommit[]>([]);
  const [message, setMessage] = useState("");
  const [selectedPath, setSelectedPath] = useState<string>();
  const [scope, setScope] = useState<DiffScope>("working");
  const [diffLayout, setDiffLayout] = useState<"side-by-side" | "inline">("side-by-side");
  const [diff, setDiff] = useState<{ original: string; modified: string }>();
  const [commitDetails, setCommitDetails] = useState("");
  const [amend, setAmend] = useState(false);
  const [conflictPath, setConflictPath] = useState("");
  const [conflictStages, setConflictStages] = useState<ConflictStages>();
  const [manualResolution, setManualResolution] = useState("");
  const [aiSummary, setAiSummary] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    if (!workspaceId) return;
    try {
      setError("");
      const next = await api.gitStatus(workspaceId);
      setStatus(next);
      if (!next.is_repository) {
        setBranches([]); setRemotes([]); setTags([]); setStashes([]); setHistory([]); setDiff(undefined);
        return;
      }
      const [branchData, remoteData, tagData, stashData, historyData] = await Promise.all([
        api.gitBranches(workspaceId), api.gitRemotes(workspaceId), api.gitTags(workspaceId),
        api.gitStash(workspaceId, "list"), api.gitHistory(workspaceId),
      ]);
      setBranches(branchData.branches);
      setRemotes(remoteData);
      setTags(tagData);
      setStashes(Array.isArray(stashData) ? stashData : []);
      setHistory(historyData);
      if (!remoteData.some((remote) => remote.name === remoteName)) setRemoteName(remoteData[0]?.name ?? "origin");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Git status failed");
    }
  }, [workspaceId, remoteName]);

  useEffect(() => { void refresh(); }, [refresh, gitRefreshToken]);
  useEffect(() => {
    if (!workspaceId || !status?.is_repository || !selectedPath) { setDiff(undefined); return; }
    void api.gitDiffContents(workspaceId, selectedPath, scope).then(setDiff).catch((reason: unknown) => {
      setDiff(undefined);
      setError(reason instanceof Error ? reason.message : "Could not load file diff");
    });
  }, [workspaceId, selectedPath, scope, status?.is_repository, gitRefreshToken]);

  const run = async (operation: () => Promise<unknown>, success: string) => {
    try {
      setBusy(true); setError(""); setNotice("");
      await operation();
      setNotice(success);
      refreshGit();
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Git operation failed");
    } finally { setBusy(false); }
  };

  const groups = useMemo(() => groupGitFiles(status), [status]);
  const stagedCount = groups.staged.length;
  const changedCount = groups.changes.length + groups.untracked.length + groups.conflicts.length;
  const localBranches = branches.filter((branch) => !branch.remote);
  const remoteBranches = branches.filter((branch) => branch.remote);
  const currentBranch = status?.branch ?? "HEAD";

  const commit = () => {
    if (!workspaceId || !message.trim() || (!amend && stagedCount === 0)) return;
    if (amend && !window.confirm("Amend the last commit? This rewrites local history.")) return;
    void run(async () => { await api.gitCommit(workspaceId, message, amend); setMessage(""); }, amend ? "Previous commit amended." : "Commit created.");
  };

  const generateCommitText = async (summary: boolean) => {
    if (!workspaceId) return;
    await run(async () => {
      const stagedDiff = (await api.gitDiff(workspaceId, undefined, "staged")).diff;
      if (!stagedDiff.trim()) throw new Error("Stage changes before asking Mantis to summarize them.");
      const result = await api.chat({ task_id: crypto.randomUUID(), task: summary
        ? "Summarize the staged Git changes in 2 to 4 concise bullet points. Do not suggest edits."
        : "Write one concise imperative Git commit message for the staged changes. Return only the message, no quotes or explanation.",
        mode: "ask", workspace_id: workspaceId, conversation_id: useMantisStore.getState().conversationId ?? undefined, selection: stagedDiff, model_profile: "general" });
      if (summary) setAiSummary(result.answer);
      else setMessage(result.answer.trim().split("\n").find((line) => line.trim())?.replace(/^[-*#`\s]+|[`\s]+$/g, "") ?? "");
    }, summary ? "Staged change summary is ready." : "Commit message suggestion is ready.");
  };

  const sync = () => {
    if (!workspaceId || !status?.upstream) { setError("Set an upstream branch before syncing."); return; }
    if (!window.confirm(`Fetch, fast-forward from ${status.upstream}, then push ${currentBranch} if needed?`)) return;
    void run(async () => {
      await api.gitRemote(workspaceId, "fetch", remoteName);
      const fresh = await api.gitStatus(workspaceId);
      if (fresh.ahead && fresh.behind) throw new Error("Your branch has diverged. Compare branches and resolve the divergence before syncing.");
      if (fresh.behind) {
        if (fresh.files.length) throw new Error("Commit or stash local changes before pulling incoming commits.");
        await api.gitRemote(workspaceId, "pull", remoteName, fresh.branch ?? undefined, true);
      }
      if (fresh.ahead) await api.gitRemote(workspaceId, "push", remoteName, fresh.branch ?? undefined, true);
    }, "Git synchronization completed.");
  };

  const openConflict = async (path: string) => {
    if (!workspaceId) return;
    try {
      const stages = await api.gitConflictStages(workspaceId, path);
      setConflictPath(path); setConflictStages(stages);
      setManualResolution((await api.gitDiffContents(workspaceId, path, "head")).modified);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not inspect conflict stages"); }
  };

  const resolveConflict = (resolution: "current" | "incoming" | "both" | "manual") => {
    if (!workspaceId || !conflictPath || !window.confirm(`Resolve ${conflictPath} using ${resolution === "manual" ? "your edited version" : resolution}?`)) return;
    void run(async () => {
      await api.gitResolveConflict(workspaceId, conflictPath, resolution, resolution === "manual" ? manualResolution : undefined);
      setConflictPath(""); setConflictStages(undefined);
    }, "Conflict resolution staged.");
  };

  const configureRemote = () => {
    if (!workspaceId) return;
    const name = window.prompt("Remote name", remoteName || "origin")?.trim();
    if (!name) return;
    const url = window.prompt("Remote HTTPS or SSH URL", remotes.find((remote) => remote.name === name)?.fetch_url ?? "")?.trim();
    if (!url) return;
    void run(() => api.gitConfigureRemote(workspaceId, name, url), "Remote configured.");
  };

  const group = (title: string, rows: GitFileStatus[], action: "stage" | "unstage") => rows.length ? <div className="git-group" key={title}>
    <div className="git-group-heading"><span>{title} <small>{rows.length}</small></span></div>
    {rows.map((file) => <div className="git-file-row" key={`${title}:${file.path}`}>
      <button onClick={() => { setSelectedPath(file.path); onOpen(file.path); }} title="Open side-by-side diff">
        <span className={`git-badge git-status-${file.index !== " " ? file.index.toLowerCase() : file.worktree.toLowerCase()}`}>{file.conflict ? "!" : file.index !== " " ? file.index : file.worktree}</span>
        <span>{file.original_path ? `${file.original_path} → ${file.path}` : file.path}</span>
      </button>
      <span className="git-actions">
        <button disabled={busy} onClick={() => workspaceId && void run(() => action === "stage" ? api.gitStage(workspaceId, [file.path]) : api.gitUnstage(workspaceId, [file.path]), action === "stage" ? "File staged." : "File unstaged.")} title={action === "stage" ? "Stage file" : "Unstage file"}>{action === "stage" ? <Plus size={13} /> : <Minus size={13} />}</button>
        {action === "stage" && !file.conflict && <button disabled={busy} onClick={() => workspaceId && window.confirm(`Discard changes to ${file.path}? This cannot be undone.`) && void run(() => api.gitDiscard(workspaceId, [file.path]), "Changes discarded.")} title="Discard changes"><Trash2 size={13} /></button>}
        {file.conflict && <button disabled={busy} onClick={() => void openConflict(file.path)} title="Inspect and resolve conflict"><CircleAlert size={13} /></button>}
      </span>
    </div>)}
  </div> : null;

  if (!workspaceId) return <section className="side-panel git-panel"><div className="empty-panel"><GitBranch size={24} /><span>Open a workspace to inspect Git.</span></div></section>;
  if (error && !status) return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div><p className="error-text">{error}</p></section>;
  if (status && !status.is_repository) return <section className="side-panel git-panel"><div className="panel-heading"><span>Source control</span><button onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button></div><div className="empty-panel"><GitBranch size={24} /><span>This workspace is not a Git repository.</span><button disabled={busy} onClick={() => void run(() => api.gitInit(workspaceId), "Repository initialized.")}>Initialize repository</button></div></section>;

  return <section className="side-panel git-panel">
    <div className="panel-heading"><span>Source control</span><div className="panel-actions"><button disabled={busy} onClick={() => void refresh()} title="Refresh Git status"><RefreshCw size={14} /></button><button disabled={busy} onClick={() => { const name = window.prompt("New branch name"); if (name?.trim()) void run(() => api.gitCreateBranch(workspaceId, name.trim()), "Branch created and checked out."); }} title="Create branch"><Plus size={14} /></button></div></div>
    <div className="git-repository-label" title={workspaceName ?? "Current workspace"}>{workspaceName ?? "Current workspace"}</div>
    <div className="git-toolbar"><GitBranch size={14} /><select value={localBranches.some((branch) => branch.name === currentBranch) ? currentBranch : ""} onChange={(event) => event.target.value && void run(() => api.gitCheckout(workspaceId, event.target.value), "Branch switched.")} aria-label="Current branch"><option value="" disabled>{currentBranch}</option>{localBranches.map((branch) => <option key={branch.name} value={branch.name}>{branch.name}</option>)}</select><span className="git-sync" title={status?.upstream ? `Tracking ${status.upstream}` : "No upstream configured"}>↑{status?.ahead ?? 0} ↓{status?.behind ?? 0}</span></div>
    {!status?.upstream && localBranches.length > 0 && remotes.length > 0 && <button className="git-publish" disabled={busy} onClick={() => window.confirm(`Publish ${currentBranch} to ${remoteName}?`) && void run(() => api.gitPublishBranch(workspaceId, remoteName, currentBranch), "Branch published and upstream configured.")}><ArrowUpFromLine size={12} />Publish branch</button>}
    <div className="git-sync-actions">
      <button disabled={busy || remotes.length === 0} onClick={() => void run(() => api.gitRemote(workspaceId, "fetch", remoteName), "Fetched from remote.")}><Download size={12} />Fetch</button>
      <button disabled={busy || remotes.length === 0 || !status?.upstream} onClick={() => window.confirm(`Fast-forward from ${status?.upstream}?`) && void run(() => api.gitRemote(workspaceId, "pull", remoteName, currentBranch, true), "Pulled incoming changes.")}><ArrowDownToLine size={12} />Pull</button>
      <button disabled={busy || remotes.length === 0 || !status?.upstream} onClick={() => window.confirm(`Push commits on ${currentBranch} to ${status?.upstream}?`) && void run(() => api.gitRemote(workspaceId, "push", remoteName, currentBranch, true), "Pushed outgoing commits.")}><ArrowUpFromLine size={12} />Push</button>
      <button disabled={busy || remotes.length === 0 || !status?.upstream} onClick={sync}><RefreshCw size={12} />Sync</button>
    </div>
    {error && <p className="error-text">{error}</p>}{notice && <p className="settings-result">{notice}</p>}
    <div className="git-counts"><span>{changedCount} changes</span><span>{stagedCount} staged</span><span>{groups.conflicts.length} conflicts</span></div>
    <div className="git-actions-bar"><button disabled={busy || changedCount === 0} onClick={() => void run(() => api.gitStageAll(workspaceId), "All changes staged.")}><Plus size={12} />Stage all</button><button disabled={busy || stagedCount === 0} onClick={() => void run(() => api.gitUnstageAll(workspaceId), "All changes unstaged.")}><Minus size={12} />Unstage all</button><button disabled={busy || changedCount === 0} onClick={() => window.confirm("Stash all working changes?") && void run(() => api.gitStash(workspaceId, "push", undefined, true), "Changes stashed.")}><Download size={12} />Stash</button></div>
    {group("Staged Changes", groups.staged, "unstage")}{group("Changes", groups.changes, "stage")}{group("Untracked", groups.untracked, "stage")}{group("Conflicts", groups.conflicts, "stage")}
    {changedCount === 0 && <p className="git-empty">Working tree clean.</p>}
    <div className="git-commit-box"><textarea value={message} onChange={(event) => setMessage(event.target.value)} placeholder="Commit message" aria-label="Commit message" /><div className="git-commit-actions"><button disabled={busy || stagedCount === 0} onClick={() => void generateCommitText(false)}>AI message</button><button disabled={busy || stagedCount === 0} onClick={() => void generateCommitText(true)}>Summarize staged</button><label><input type="checkbox" checked={amend} onChange={(event) => setAmend(event.target.checked)} />Amend</label><button onClick={commit} disabled={busy || !message.trim() || (!amend && stagedCount === 0)}><Upload size={13} />Commit</button></div></div>
    {aiSummary && <div className="git-ai-summary"><strong>Staged summary</strong><pre>{aiSummary}</pre><button onClick={() => setAiSummary("")}>Dismiss</button></div>}
    <div className="git-diff-toolbar"><label>Diff <select value={scope} onChange={(event) => setScope(event.target.value as DiffScope)}><option value="working">Working tree</option><option value="staged">Staged</option><option value="head">HEAD</option></select></label><button disabled={!selectedPath} onClick={() => setDiffLayout((value) => value === "side-by-side" ? "inline" : "side-by-side")}>{diffLayout === "side-by-side" ? "Inline" : "Side by side"}</button></div>
    {selectedPath && <div className="git-diff-title">{selectedPath}</div>}
    {diff && <DiffEditor height="260px" language={fileLanguage(selectedPath ?? "txt")} original={diff.original} modified={diff.modified} options={{ readOnly: true, renderSideBySide: diffLayout === "side-by-side", minimap: { enabled: false }, scrollBeyondLastLine: false, automaticLayout: true, wordWrap: "on" }} />}
    {!selectedPath && <pre className="git-diff">Select a changed file to view its diff.</pre>}
    {commitDetails && <div className="git-details"><button onClick={() => setCommitDetails("")}>Close commit details</button><pre>{commitDetails}</pre></div>}
    <details className="git-section" open><summary><History size={13} />Commit history <span>{history.length}</span></summary>
      {history.map((commit) => <div className="git-commit-row" key={commit.hash}><button className="git-commit-main" onClick={() => void api.gitShowCommit(workspaceId, commit.hash).then((result) => setCommitDetails(result.output)).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Commit details failed"))}><code>{commit.graph || "●"} {commit.short_hash ?? commit.hash.slice(0, 8)}</code><span>{commit.message}</span><small>{commit.author} · {new Date(commit.date).toLocaleString()}</small></button><div className="git-row-actions"><button title="Revert commit" onClick={() => window.confirm(`Create a revert commit for ${commit.short_hash ?? commit.hash.slice(0, 8)}?`) && void run(() => api.gitRevert(workspaceId, commit.hash), "Revert commit created.")}><RotateCcw size={12} /></button><button title="Cherry-pick commit" onClick={() => window.confirm(`Cherry-pick ${commit.short_hash ?? commit.hash.slice(0, 8)} onto ${currentBranch}?`) && void run(() => api.gitCherryPick(workspaceId, commit.hash), "Commit cherry-picked.")}><Check size={12} /></button><button title="Reset to this commit (soft)" onClick={() => window.confirm(`Soft reset ${currentBranch} to ${commit.short_hash ?? commit.hash.slice(0, 8)}? Changes will remain staged.`) && void run(() => api.gitReset(workspaceId, commit.hash, "soft"), "Branch reset; changes remain staged.")}><RotateCcw size={12} /></button></div></div>)}
      {!history.length && <p className="git-empty">No commits yet.</p>}
    </details>
    <details className="git-section"><summary><GitBranch size={13} />Branches <span>{branches.length}</span></summary>
      <div className="git-subsection-heading">Local</div>
      {localBranches.map((branch) => <div className="git-management-row" key={branch.name}><button disabled={branch.current} onClick={() => void run(() => api.gitCheckout(workspaceId, branch.name), "Branch switched.")}>{branch.current ? "● " : ""}{branch.name}</button><small>{branch.upstream || (branch.current ? "current" : "local")}</small><button title="Rename branch" onClick={() => { const next = window.prompt("Rename branch", branch.name); if (next?.trim() && next !== branch.name) void run(() => api.gitRenameBranch(workspaceId, branch.name, next.trim()), "Branch renamed."); }}><ChevronDown size={12} /></button><button title="Delete branch" disabled={branch.current} onClick={() => window.confirm(`Delete local branch ${branch.name}?`) && void run(() => api.gitDeleteBranch(workspaceId, branch.name), "Branch deleted.")}><Trash2 size={12} /></button></div>)}
      <div className="git-subsection-heading">Remote</div>
      {remoteBranches.map((branch) => <div className="git-management-row" key={branch.name}><span>{branch.name}</span><button disabled={busy} onClick={() => window.confirm(`Check out ${branch.name} as a local tracking branch?`) && void run(() => api.gitCheckout(workspaceId, branch.name), "Remote branch checked out.")}>Checkout</button></div>)}
      <div className="git-branch-actions"><button onClick={() => { const from = window.prompt("Merge branch into current", localBranches.find((branch) => !branch.current)?.name ?? ""); if (from && window.confirm(`Merge ${from} into ${currentBranch}?`) ) void run(() => api.gitMerge(workspaceId, from), "Merge completed."); }}><GitMerge size={12} />Merge</button><button onClick={() => { const from = window.prompt("Rebase current branch onto", status?.upstream ?? "main"); if (from && window.confirm(`Rebase ${currentBranch} onto ${from}?`) ) void run(() => api.gitRebase(workspaceId, from), "Rebase completed."); }}><RotateCcw size={12} />Rebase</button><button disabled={!status?.upstream} onClick={() => window.confirm(`Configure ${currentBranch} to track ${remoteName}/${currentBranch}?`) && void run(() => api.gitSetUpstream(workspaceId, remoteName, currentBranch), "Upstream configured.")}>Set upstream</button></div>
    </details>
    <details className="git-section"><summary><ArrowDownToLine size={13} />Stashes <span>{stashes.length}</span></summary>
      {stashes.map((stash) => <div className="git-management-row" key={stash.ref}><span>{stash.message}</span><button onClick={() => window.confirm(`Apply ${stash.ref}?`) && void run(() => api.gitStash(workspaceId, "apply", stash.ref, true), "Stash applied.")}>Apply</button><button onClick={() => window.confirm(`Pop ${stash.ref} and remove it from the stash list?`) && void run(() => api.gitStash(workspaceId, "pop", stash.ref, true), "Stash popped.")}>Pop</button><button onClick={() => window.confirm(`Drop ${stash.ref}?`) && void run(() => api.gitStash(workspaceId, "drop", stash.ref, true), "Stash dropped.")}><Trash2 size={12} /></button></div>)}
      {!stashes.length && <p className="git-empty">No saved stashes.</p>}
    </details>
    <details className="git-section"><summary><Tag size={13} />Tags <span>{tags.length}</span></summary>
      <button className="git-inline-action" onClick={() => { const name = window.prompt("New tag name"); if (name?.trim()) { const annotated = window.confirm("Create an annotated tag with a message?"); const message = annotated ? window.prompt("Tag message", name) ?? "" : ""; void run(() => api.gitCreateTag(workspaceId, name.trim(), undefined, message), "Tag created."); } }}><Plus size={12} />Create tag</button>
      {tags.map((tag) => <div className="git-management-row" key={tag.name}><span>{tag.name}</span><small>{tag.date}</small><button title="Delete tag" onClick={() => window.confirm(`Delete local tag ${tag.name}?`) && void run(() => api.gitDeleteTag(workspaceId, tag.name), "Tag deleted.")}><Trash2 size={12} /></button></div>)}
    </details>
    <details className="git-section"><summary><RefreshCw size={13} />Remotes <span>{remotes.length}</span></summary>
      <button className="git-inline-action" onClick={configureRemote}><Plus size={12} />Add or change remote</button>
      {remotes.map((remote) => <div className="git-remote-row" key={remote.name}><strong>{remote.name}</strong><code title={remote.fetch_url}>{remote.fetch_url}</code></div>)}
      {remotes.length > 0 && <label className="git-remote-select">Active remote<select value={remoteName} onChange={(event) => setRemoteName(event.target.value)}>{remotes.map((remote) => <option key={remote.name} value={remote.name}>{remote.name}</option>)}</select></label>}
    </details>

    {conflictStages && <div className="git-modal-backdrop"><section className="git-conflict-modal" role="dialog" aria-modal="true" aria-label={`Resolve ${conflictPath}`}><header><strong>Resolve {conflictPath}</strong><button onClick={() => { setConflictStages(undefined); setConflictPath(""); }}>Close</button></header><div className="git-conflict-columns"><div><strong>Base</strong><pre>{conflictStages.base ?? "File did not exist in the common base."}</pre></div><div><strong>Current</strong><pre>{conflictStages.current ?? "File was deleted on the current branch."}</pre></div><div><strong>Incoming</strong><pre>{conflictStages.incoming ?? "File was deleted on the incoming branch."}</pre></div></div><label>Manual resolution<textarea value={manualResolution} onChange={(event) => setManualResolution(event.target.value)} /></label><footer><button onClick={() => resolveConflict("current")}>Accept current</button><button onClick={() => resolveConflict("incoming")}>Accept incoming</button><button onClick={() => resolveConflict("both")}>Accept both</button><button className="primary-action" onClick={() => resolveConflict("manual")}>Stage manual resolution</button></footer></section></div>}
  </section>;
}
