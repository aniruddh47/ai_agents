import { useCallback, useEffect, useMemo, useState } from "react";
import { Bell, ExternalLink, GitBranch, GitFork, Github, GitPullRequest, LoaderCircle, LockKeyhole, Plus, RefreshCw, Star, UnlockKeyhole } from "lucide-react";
import { api, githubApi, type GitHubAccount, type GitHubActions, type GitHubBranch, type GitHubCollaborator, type GitHubCommit, type GitHubCompare, type GitHubIssue, type GitHubIssueComment, type GitHubInsights, type GitHubNotification, type GitHubPullDetails, type GitHubPullRequest, type GitHubRelease, type GitHubRepository } from "../services/api";

type Tab = "overview" | "branches" | "commits" | "compare" | "issues" | "pulls" | "actions" | "releases" | "team" | "insights" | "notifications" | "context";
const tabs: Array<{ id: Tab; label: string }> = [
  { id: "overview", label: "Overview" }, { id: "branches", label: "Branches" }, { id: "commits", label: "Commits" },
  { id: "compare", label: "Compare" }, { id: "issues", label: "Issues" }, { id: "pulls", label: "PRs" },
  { id: "actions", label: "Actions" }, { id: "releases", label: "Releases" }, { id: "team", label: "Team" },
  { id: "insights", label: "Insights" }, { id: "notifications", label: "Alerts" }, { id: "context", label: "AI context" },
];

function ask(label: string, initial = ""): string | null {
  const value = window.prompt(label, initial);
  return value?.trim() || null;
}

export function GitHubPanel({ onOpenWorkspace }: { onOpenWorkspace?: (path: string) => Promise<void> }) {
  const [account, setAccount] = useState<GitHubAccount | null>(null);
  const [repositories, setRepositories] = useState<GitHubRepository[]>([]);
  const [selected, setSelected] = useState("");
  const [tab, setTab] = useState<Tab>("overview");
  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("all");
  const [visibility, setVisibility] = useState("all");
  const [issueState, setIssueState] = useState<"open" | "closed" | "all">("open");
  const [issueSearch, setIssueSearch] = useState("");
  const [pullState, setPullState] = useState<"open" | "closed" | "all">("open");
  const [branches, setBranches] = useState<GitHubBranch[]>([]);
  const [branch, setBranch] = useState("");
  const [base, setBase] = useState("");
  const [head, setHead] = useState("");
  const [commits, setCommits] = useState<GitHubCommit[]>([]);
  const [comparison, setComparison] = useState<GitHubCompare | null>(null);
  const [collaborators, setCollaborators] = useState<GitHubCollaborator[]>([]);
  const [insights, setInsights] = useState<GitHubInsights | null>(null);
  const [issues, setIssues] = useState<GitHubIssue[]>([]);
  const [issueComments, setIssueComments] = useState<{ number: number; values: GitHubIssueComment[] } | null>(null);
  const [pulls, setPulls] = useState<GitHubPullRequest[]>([]);
  const [pullDetails, setPullDetails] = useState<GitHubPullDetails | null>(null);
  const [actions, setActions] = useState<GitHubActions | null>(null);
  const [jobs, setJobs] = useState<Record<number, Awaited<ReturnType<typeof githubApi.workflowJobs>>>>({});
  const [logs, setLogs] = useState<Record<number, string>>({});
  const [releases, setReleases] = useState<GitHubRelease[]>([]);
  const [notifications, setNotifications] = useState<GitHubNotification[]>([]);
  const [repoContext, setRepoContext] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reauthRequired, setReauthRequired] = useState(false);

  const refreshAccount = useCallback(async () => {
    try {
      const value = await githubApi.account();
      setAccount(value);
      if (value.connected) setRepositories(await githubApi.repositories(query));
      else setRepositories([]);
      setReauthRequired(false); setError(""); setNotice("");
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Could not reach the GitHub API.";
      setNotice("");
      setError(message);
      if (/authorization expired|was revoked|reconnect the account|credentials cannot be decrypted/i.test(message)) setReauthRequired(true);
    }
  }, [query]);

  const run = useCallback(async (operation: () => Promise<void>) => {
    setBusy(true); setError(""); setNotice("");
    try { await operation(); } catch (cause) {
      const message = cause instanceof Error ? cause.message : "GitHub request failed.";
      setError(message);
      if (/authorization expired|was revoked|reconnect the account|credentials cannot be decrypted/i.test(message)) setReauthRequired(true);
    } finally { setBusy(false); }
  }, []);

  useEffect(() => { void refreshAccount(); }, [refreshAccount]);
  useEffect(() => {
    if (!repositories.length) { setSelected(""); return; }
    if (!repositories.some((repo) => repo.full_name === selected)) setSelected(repositories[0].full_name);
  }, [repositories, selected]);

  const loadBranches = useCallback(async () => {
    const value = await githubApi.branches(selected);
    setBranches(value);
    if (!branch && value.length) setBranch(value[0].name);
    if (!base && value.length) setBase(value[0].name);
    if (!head && value.length > 1) setHead(value[1].name);
  }, [selected, branch, base, head]);

  useEffect(() => {
    if (!account?.connected) return;
    if (tab === "branches" || tab === "commits" || tab === "compare" || tab === "pulls") void run(loadBranches);
    if (tab === "commits" && selected) void run(async () => setCommits(await githubApi.commits(selected, branch)));
    if (tab === "issues" && selected) void run(async () => setIssues(await githubApi.issues(selected, issueState, issueSearch)));
    if (tab === "pulls" && selected) void run(async () => setPulls(await githubApi.pulls(selected, pullState)));
    if (tab === "actions" && selected) void run(async () => setActions(await githubApi.actions(selected)));
    if (tab === "releases" && selected) void run(async () => setReleases(await githubApi.releases(selected)));
    if (tab === "team" && selected) void run(async () => setCollaborators(await githubApi.collaborators(selected)));
    if (tab === "insights" && selected) void run(async () => setInsights(await githubApi.insights(selected)));
    if (tab === "notifications") void run(async () => setNotifications(await githubApi.notifications()));
    if (tab === "context" && selected) void run(async () => setRepoContext((await githubApi.repositoryContext(selected)).context));
  }, [account?.connected, tab, selected, branch, issueState, issueSearch, pullState, loadBranches, run]);

  const languages = useMemo(() => [...new Set(repositories.map((repo) => repo.language).filter(Boolean))].sort(), [repositories]);
  const filtered = useMemo(() => repositories.filter((repo) => (language === "all" || repo.language === language) && (visibility === "all" || (visibility === "private") === repo.private)), [repositories, language, visibility]);

  const connect = () => {
    // Open synchronously in the click handler so browser popup blockers allow OAuth.
    const popup = window.open("about:blank", "github-oauth", "popup,width=720,height=760");
    if (!popup) { setError("Allow popups for this local site to reconnect GitHub."); return; }
    void run(async () => {
      try {
        const { authorization_url } = await githubApi.oauthStart();
        popup.location.href = authorization_url;
      } catch (cause) {
        popup.close();
        throw cause;
      }
      setNotice("Complete GitHub authorization in the popup. It will close and refresh this panel after the callback succeeds.");
    const poll = window.setInterval(() => {
      if (popup.closed) { window.clearInterval(poll); setNotice("Checking the new GitHub connection…"); void refreshAccount(); }
    }, 800);
    });
  };

  const createRepository = () => {
    const name = ask("New repository name"); if (!name) return;
    const description = window.prompt("Repository description") ?? "";
    const isPrivate = window.confirm("Create this repository as private? Select Cancel for public.");
    if (!window.confirm(`Create ${isPrivate ? "private" : "public"} repository “${name}”?`)) return;
    void run(async () => { await githubApi.createRepository(name, description, isPrivate); await refreshAccount(); setNotice("Repository created."); });
  };

  if (!account?.connected) return <section className="side-panel github-panel"><div className="panel-heading"><span>GitHub</span><button onClick={() => void refreshAccount()} title="Refresh connection"><RefreshCw size={14} /></button></div>{error && <p className="error-text">{error}</p>}<div className="github-connect"><Github size={32} /><h2>Connect GitHub</h2><p>Connect an account to manage repositories, branches, issues, pull requests, Actions, releases and notifications.</p>{account?.configuration_error && <p className="error-text">{account.configuration_error}</p>}{account?.missing_configuration?.length ? <p className="github-muted">Server setup required: {account.missing_configuration.join(", ")}</p> : null}<button className="github-primary" disabled={busy || account?.configured === false} onClick={connect}>{busy ? <LoaderCircle className="spin" size={14} /> : <Github size={14} />} Connect account</button>{notice && <p className="github-muted">{notice}</p>}</div></section>;

  const selectedRepo = repositories.find((repo) => repo.full_name === selected);
  const confirm = (text: string) => window.confirm(text);
  const closeIssue = (issue: GitHubIssue) => {
    const state = issue.state === "open" ? "closed" : "open";
    if (!confirm(`${state === "closed" ? "Close" : "Reopen"} issue #${issue.number}?`)) return;
    void run(async () => { await githubApi.updateIssue(selected, issue.number, { state }); setIssues(await githubApi.issues(selected, issueState, issueSearch)); });
  };
  const issueComment = (issue: GitHubIssue) => {
    const body = ask(`Comment on issue #${issue.number}`); if (!body || !confirm(`Post this comment on issue #${issue.number}?`)) return;
    void run(async () => { await githubApi.commentIssue(selected, issue.number, body); setIssueComments({ number: issue.number, values: await githubApi.issueComments(selected, issue.number) }); });
  };
  const createPull = () => {
    if (branches.length < 2) { setError("Create a feature branch before opening a pull request."); return; }
    const title = ask("Pull request title"); if (!title) return;
    const headRef = ask(`Head branch (available: ${branches.map((item) => item.name).join(", ")})`, branches.find((item) => item.name !== selectedRepo?.default_branch)?.name ?? ""); if (!headRef) return;
    const baseRef = ask("Base branch", selectedRepo?.default_branch ?? "main"); if (!baseRef) return;
    const body = window.prompt("Pull request description") ?? "";
    const draft = window.confirm("Create as a draft pull request? Select Cancel for ready for review.");
    if (!confirm(`Create ${draft ? "draft " : ""}pull request “${title}” from ${headRef} into ${baseRef}?`)) return;
    void run(async () => { await githubApi.createPull(selected, title, body, headRef, baseRef, draft); setPulls(await githubApi.pulls(selected)); setNotice("Pull request created."); });
  };
  const performPull = (pull: GitHubPullRequest, action: "details" | "comment" | "review" | "merge" | "close") => {
    if (action === "details") { void run(async () => { const [details, comments] = await Promise.all([githubApi.pullDetails(selected, pull.number), githubApi.issueComments(selected, pull.number)]); setPullDetails(details); setIssueComments({ number: pull.number, values: comments }); }); return; }
    if (action === "comment") { const body = ask(`Comment on pull request #${pull.number}`); if (!body || !confirm(`Post comment on pull request #${pull.number}?`)) return; void run(async () => { await githubApi.commentPull(selected, pull.number, body); setNotice("Comment posted."); }); return; }
    if (action === "review") { const event = ask("Review action: APPROVE, REQUEST_CHANGES, or COMMENT", "APPROVE")?.toUpperCase(); if (!event || !["APPROVE", "REQUEST_CHANGES", "COMMENT"].includes(event)) { setError("Choose APPROVE, REQUEST_CHANGES, or COMMENT."); return; } const body = window.prompt("Review comment") ?? ""; if (!confirm(`${event.replace("_", " ")} pull request #${pull.number}?`)) return; void run(async () => { await githubApi.reviewPull(selected, pull.number, event as "APPROVE" | "REQUEST_CHANGES" | "COMMENT", body); setNotice("Review submitted."); }); return; }
    if (action === "merge") { const method = ask("Merge method: merge, squash, or rebase", "squash")?.toLowerCase(); if (!method || !["merge", "squash", "rebase"].includes(method)) { setError("Choose merge, squash, or rebase."); return; } if (!confirm(`Merge pull request #${pull.number} using ${method}?`)) return; void run(async () => { await githubApi.mergePull(selected, pull.number, method as "merge" | "squash" | "rebase"); setPulls(await githubApi.pulls(selected, pullState)); }); return; }
    const state = pull.state === "open" ? "closed" : "open"; if (!confirm(`${state === "closed" ? "Close" : "Reopen"} pull request #${pull.number}?`)) return; void run(async () => { await githubApi.updatePull(selected, pull.number, state); setPulls(await githubApi.pulls(selected, pullState)); });
  };
  const loadJobs = (runId: number) => void run(async () => { const value = await githubApi.workflowJobs(selected, runId); setJobs((old) => ({ ...old, [runId]: value })); });
  const loadLogs = (runId: number) => void run(async () => { const value = (await githubApi.workflowLogs(selected, runId)).logs; setLogs((old) => ({ ...old, [runId]: value })); });

  return <section className="side-panel github-panel">
    <div className="panel-heading"><span>GitHub</span><div className="panel-actions"><button onClick={() => void run(refreshAccount)} title="Refresh GitHub"><RefreshCw size={14} /></button><button onClick={() => void run(async () => { await githubApi.disconnect(); setAccount((old) => old ? { ...old, connected: false, username: "" } : null); setRepositories([]); })} title="Disconnect account"><UnlockKeyhole size={14} /></button></div></div>
    <div className="github-account">{account.avatar_url && <img src={account.avatar_url} alt="" onError={(event) => { event.currentTarget.hidden = true; }} />}<strong>{account.username}</strong><span className={reauthRequired ? "github-auth-expired" : ""}>{reauthRequired ? "Reauthorization required" : "Connected"}</span></div>
    {error && <p className="error-text">{error}</p>}{reauthRequired && <div className="github-reauth"><p>Your saved connection is no longer accepted by GitHub. Reauthorize to restore repository data.</p><button className="github-primary" disabled={busy} onClick={connect}><Github size={14} /> Reconnect GitHub</button></div>}{notice && <p className="github-notice">{notice}</p>}
    <div className="github-repos-heading"><strong>Repositories</strong><span>{filtered.length}</span><button onClick={() => setTab("notifications")} title="GitHub notifications"><Bell size={13} /></button><button onClick={createRepository} title="Create repository"><Plus size={14} /> New</button></div>
    <input className="github-search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search repositories" aria-label="Search repositories" />
    <div className="github-filters"><select value={language} onChange={(event) => setLanguage(event.target.value)} aria-label="Filter by language"><option value="all">All languages</option>{languages.map((item) => <option key={item}>{item}</option>)}</select><select value={visibility} onChange={(event) => setVisibility(event.target.value)} aria-label="Filter by visibility"><option value="all">All visibility</option><option value="private">Private</option><option value="public">Public</option></select></div>
    <div className="github-repo-list">{filtered.map((repo) => <button key={repo.id} className={`github-repo ${selected === repo.full_name ? "selected" : ""}`} onClick={() => { setSelected(repo.full_name); setTab("overview"); setPullDetails(null); setIssueComments(null); }}><span className="github-repo-title">{repo.private ? <LockKeyhole size={12} /> : <UnlockKeyhole size={12} />}{repo.full_name}</span><small>{repo.description || "No description"}</small><span className="github-repo-stats">{repo.language && <span>{repo.language}</span>}<span><Star size={11} />{repo.stars}</span><span><GitFork size={11} />{repo.forks}</span><span>{repo.open_issues} issues</span></span></button>)}{!filtered.length && <p className="github-muted">{error ? "Reconnect GitHub to load repositories." : "No repositories match these filters."}</p>}</div>
    {!selected && tab === "notifications" && <div className="github-content"><div className="github-content-heading"><strong>GitHub notifications</strong></div>{notifications.map((item) => <div className="github-item" key={item.id}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>{item.unread ? "● " : ""}{item.title}</strong><small>{item.repository} · {item.reason}</small></a>{item.unread && <button className="github-read" onClick={() => void run(async () => { await githubApi.markNotificationRead(item.id); setNotifications((old) => old.map((value) => value.id === item.id ? { ...value, unread: false } : value)); })}>Mark read</button>}</div>)}{!notifications.length && !busy && <p className="github-muted">No notifications.</p>}</div>}
    {selected && <><nav className="github-tabs" aria-label="Repository views">{tabs.map((item) => <button key={item.id} className={tab === item.id ? "active" : ""} onClick={() => setTab(item.id)}>{item.id === "notifications" ? <Bell size={13} /> : item.label}</button>)}</nav>
      <div className="github-content">
        {tab === "overview" && selectedRepo && <><div className="github-detail-title"><strong>{selectedRepo.full_name}</strong><a href={selectedRepo.html_url} target="_blank" rel="noreferrer" title="Open on GitHub"><ExternalLink size={13} /></a></div><p>{selectedRepo.description || "No description provided."}</p><div className="github-metrics"><span><Star size={13} />{selectedRepo.stars} stars</span><span><GitFork size={13} />{selectedRepo.forks} forks</span><span>{selectedRepo.open_issues} open issues</span></div><p className="github-muted">Default branch: {selectedRepo.default_branch || "unknown"}<br />Updated {selectedRepo.updated_at ? new Date(selectedRepo.updated_at).toLocaleDateString() : "unknown"}</p><button className="github-primary" onClick={() => { const target = ask("Enter an absolute local folder path for the clone"); if (!target || !confirm(`Clone ${selectedRepo.full_name} to ${target}?`)) return; void run(async () => { await api.cloneRepository(selectedRepo.html_url, target); setNotice(`Cloned ${selectedRepo.full_name}. Opening the workspace…`); await onOpenWorkspace?.(target); }); }}><GitBranch size={13} /> Clone and open workspace</button></>}
        {tab === "branches" && <><div className="github-content-heading"><strong>Branches</strong><button onClick={() => { const name = ask("New branch name"); if (!name || !confirm(`Create branch “${name}” from the default branch?`)) return; void run(async () => { await githubApi.createBranch(selected, name); setBranches(await githubApi.branches(selected)); }); }}><Plus size={13} /> Branch</button></div>{branches.map((item) => <div className="github-item" key={item.name}><strong><GitBranch size={12} /> {item.name}</strong><small>{item.protected ? "Protected" : "Unprotected"}{item.name === selectedRepo?.default_branch ? " · default" : ""}</small></div>)}</>}
        {tab === "commits" && <><div className="github-content-heading"><strong>Recent commits</strong><select value={branch} onChange={(event) => setBranch(event.target.value)} aria-label="Commit branch">{branches.map((item) => <option key={item.name}>{item.name}</option>)}</select></div>{commits.map((item) => <a className="github-item" href={item.html_url} target="_blank" rel="noreferrer" key={item.sha}><strong>{item.message}</strong><small>{item.short_sha} · {item.author} · {item.date ? new Date(item.date).toLocaleString() : ""}</small></a>)}</>}
        {tab === "compare" && <><div className="github-content-heading"><strong>Compare branches</strong></div><div className="github-compare-controls"><select value={base} onChange={(event) => setBase(event.target.value)} aria-label="Base branch">{branches.map((item) => <option key={item.name}>{item.name}</option>)}</select><span>into</span><select value={head} onChange={(event) => setHead(event.target.value)} aria-label="Compare branch">{branches.map((item) => <option key={item.name}>{item.name}</option>)}</select><button disabled={!base || !head || base === head} onClick={() => void run(async () => setComparison(await githubApi.compare(selected, base, head)))}>Compare</button></div>{comparison && <><p className="github-muted">{comparison.status} · {comparison.ahead_by} ahead · {comparison.behind_by} behind · {comparison.total_commits} commits</p>{comparison.commits.map((item) => <a className="github-item" href={item.html_url} target="_blank" rel="noreferrer" key={item.sha}><strong>{item.message}</strong><small>{item.sha.slice(0, 7)} · {item.author}</small></a>)}</>}</>}
        {tab === "issues" && <>
          <div className="github-content-heading"><strong>Issues</strong><select value={issueState} onChange={(event) => setIssueState(event.target.value as "open" | "closed" | "all")} aria-label="Issue state"><option value="open">Open</option><option value="closed">Closed</option><option value="all">All</option></select><button onClick={() => {
            const title = ask("Issue title"); if (!title) return;
            const body = window.prompt("Issue description") ?? "";
            const labels = window.prompt("Labels separated by commas", "") ?? "";
            const assignees = window.prompt("GitHub usernames to assign, separated by commas", "") ?? "";
            if (!confirm(`Create issue \"${title}\" in ${selected}?`)) return;
            void run(async () => { await githubApi.createIssue(selected, title, body, labels.split(",").map((value) => value.trim()).filter(Boolean), assignees.split(",").map((value) => value.trim()).filter(Boolean)); setIssues(await githubApi.issues(selected, issueState, issueSearch)); setNotice("Issue created."); });
          }}><Plus size={13} /> New</button></div>
          <input className="github-search" value={issueSearch} onChange={(event) => setIssueSearch(event.target.value)} placeholder="Search issues by title, body, number, or author" aria-label="Search issues" />
          {issues.map((item) => <div className="github-item" key={item.number}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>#{item.number} {item.title}</strong><small>{item.author} · {item.labels.join(", ") || "no labels"}</small></a><div className="github-row-actions"><button onClick={() => closeIssue(item)}>{item.state === "open" ? "Close" : "Reopen"}</button><button onClick={() => {
            const title = ask("Update issue title", item.title); if (!title) return;
            const body = window.prompt("Update issue body", item.body) ?? item.body;
            const labels = window.prompt("Labels separated by commas", item.labels.join(", "));
            const assignees = window.prompt("GitHub usernames assigned, separated by commas", "") ?? "";
            if (!confirm(`Update issue #${item.number}?`)) return;
            void run(async () => { await githubApi.updateIssue(selected, item.number, { title, body, labels: labels === null ? undefined : labels.split(",").map((value) => value.trim()).filter(Boolean), assignees: assignees.split(",").map((value) => value.trim()).filter(Boolean) }); setIssues(await githubApi.issues(selected, issueState, issueSearch)); });
          }}>Edit</button><button onClick={() => issueComment(item)}>Comment</button><button onClick={() => void run(async () => setIssueComments({ number: item.number, values: await githubApi.issueComments(selected, item.number) }))}>Comments</button></div></div>)}
          {issueComments && <div className="github-details"><strong>Comments on #{issueComments.number}</strong>{issueComments.values.map((item) => <p key={item.id}><b>{item.author}</b>: {item.body}</p>)}</div>}
          {!issues.length && !busy && <p className="github-muted">No {issueState === "all" ? "matching" : issueState} issues.</p>}
        </>}
        {tab === "pulls" && <><div className="github-content-heading"><strong>Pull requests</strong><select value={pullState} onChange={(event) => setPullState(event.target.value as "open" | "closed" | "all")} aria-label="Pull request state"><option value="open">Open</option><option value="closed">Closed</option><option value="all">All</option></select><button onClick={createPull}><Plus size={13} /> New</button></div>{pulls.map((item) => <div className="github-item" key={item.number}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>#{item.number} {item.title}{item.draft ? " · Draft" : ""}</strong><small>{item.author} · {item.head} → {item.base}</small></a><div className="github-row-actions"><button onClick={() => performPull(item, "details")}>Details</button><button onClick={() => performPull(item, "review")}>Review</button><button onClick={() => performPull(item, "comment")}>Comment</button>{item.state === "open" && <button onClick={() => performPull(item, "merge")}>Merge</button>}<button onClick={() => performPull(item, "close")}>{item.state === "open" ? "Close" : "Reopen"}</button></div></div>)}{pullDetails && <div className="github-details"><strong>#{pullDetails.number} {pullDetails.title}</strong><p>{pullDetails.body || "No description."}</p><p>{pullDetails.files.length} changed files · mergeable: {String(pullDetails.mergeable)}</p>{pullDetails.files.map((file) => <div key={file.path}><small>{file.status} · +{file.additions} / −{file.deletions} · {file.path}</small><pre>{file.patch}</pre></div>)}<strong>Reviews</strong>{pullDetails.reviews.map((review, i) => <p key={`${review.author}-${i}`}><b>{review.author}</b> · {review.state}: {review.body}</p>)}</div>}{!pulls.length && !busy && <p className="github-muted">No {pullState === "all" ? "" : pullState} pull requests.</p>}</>}
        {tab === "pulls" && pullDetails && issueComments?.number === pullDetails.number && <div className="github-details"><strong>Comments</strong>{issueComments.values.map((item) => <p key={item.id}><b>{item.author}</b>: {item.body}</p>)}{!issueComments.values.length && <p className="github-muted">No comments yet.</p>}</div>}
        {tab === "actions" && <><div className="github-content-heading"><strong>Workflow runs</strong><button onClick={() => { const workflow = ask(`Workflow ID or filename (${(actions?.workflows ?? []).map((item) => item.name).join(", ")})`); if (!workflow) return; const ref = ask("Branch/ref to run", selectedRepo?.default_branch ?? "main"); if (!ref || !confirm(`Dispatch workflow ${workflow} on ${ref}?`)) return; const raw = window.prompt("Workflow inputs as key=value pairs, separated by commas", "") ?? ""; const inputs = Object.fromEntries(raw.split(",").map((part) => part.split("=").map((v) => v.trim())).filter((pair) => pair.length === 2 && pair[0])); void run(async () => { await githubApi.dispatchWorkflow(selected, workflow, ref, inputs); setActions(await githubApi.actions(selected)); }); }}><Plus size={13} /> Run workflow</button></div>{actions?.workflows.map((workflow) => <div className="github-item" key={workflow.id}><strong>{workflow.name}</strong><small>{workflow.state} · {workflow.path}</small></div>)}{actions?.runs.map((item) => <div className="github-item" key={item.id}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>{item.name || item.event} · {item.conclusion || item.status}</strong><small>{item.branch} · {new Date(item.created_at).toLocaleString()}</small></a><div className="github-row-actions"><button onClick={() => loadJobs(item.id)}>Jobs</button><button onClick={() => loadLogs(item.id)}>Logs</button><button onClick={() => { const action = item.status === "in_progress" || item.status === "queued" ? "cancel" : "rerun-failed-jobs"; if (!confirm(`${action === "cancel" ? "Cancel" : "Rerun failed jobs for"} workflow run ${item.id}?`)) return; void run(async () => { await githubApi.updateWorkflowRun(selected, item.id, action); setActions(await githubApi.actions(selected)); }); }}>{item.status === "in_progress" || item.status === "queued" ? "Cancel" : "Rerun failed"}</button></div>{jobs[item.id]?.map((job) => <p key={job.id} className="github-muted">{job.name}: {job.status} · {job.conclusion}</p>)}{logs[item.id] && <pre className="github-log">{logs[item.id]}</pre>}</div>)}{actions && !actions.runs.length && <p className="github-muted">No workflow runs found.</p>}</>}
        {tab === "releases" && <><div className="github-content-heading"><strong>Releases</strong><button onClick={() => { const tag = ask("Release tag"); if (!tag) return; const name = ask("Release name", tag); if (!name) return; const body = window.prompt("Release notes") ?? ""; const draft = window.confirm("Create as a draft? Select Cancel for a published release."); const prerelease = window.confirm("Mark as a prerelease?"); if (!confirm(`Create release ${name} (${tag})?`)) return; void run(async () => { await githubApi.createRelease(selected, tag, name, body, draft, prerelease); setReleases(await githubApi.releases(selected)); }); }}><Plus size={13} /> New release</button></div>{releases.map((item) => <div className="github-item" key={item.id}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>{item.name || item.tag_name}</strong><small>{item.tag_name} · {item.draft ? "Draft" : item.prerelease ? "Prerelease" : item.published_at}</small></a><p>{item.body}</p>{item.assets.map((asset) => <a key={asset.name} href={asset.browser_download_url} target="_blank" rel="noreferrer"><small>{asset.name} · {asset.download_count} downloads</small></a>)}<div className="github-row-actions"><button onClick={() => { const tag = ask("Update release tag", item.tag_name); if (!tag) return; const name = ask("Release name", item.name); if (!name) return; const body = window.prompt("Release notes", item.body) ?? item.body; if (!confirm(`Update release ${item.name}?`)) return; void run(async () => { await githubApi.updateRelease(selected, item.id, tag, name, body, item.draft, item.prerelease); setReleases(await githubApi.releases(selected)); }); }}>Edit</button><button onClick={() => { if (!confirm(`Delete release ${item.name}? This cannot be undone.`)) return; void run(async () => { await githubApi.deleteRelease(selected, item.id); setReleases(await githubApi.releases(selected)); }); }}>Delete</button></div></div>)}</>}
        {tab === "team" && <><div className="github-content-heading"><strong>Collaborators and access</strong></div>{collaborators.map((item) => <a className="github-item github-person" href={item.html_url} target="_blank" rel="noreferrer" key={item.login}>{item.avatar_url && <img src={item.avatar_url} alt="" onError={(event) => { event.currentTarget.hidden = true; }} />}<strong>{item.login}</strong><small>Permission: {item.permission}</small></a>)}{!collaborators.length && !busy && <p className="github-muted">No collaborators returned or your account cannot view repository access.</p>}</>}
        {tab === "insights" && insights && <><div className="github-content-heading"><strong>Repository insights</strong></div><div className="github-metrics"><span><Star size={13} />{insights.stars} stars</span><span><GitFork size={13} />{insights.forks} forks</span><span>{insights.watchers} watchers</span><span>{insights.open_issues} open issues</span><span>{insights.contributors} contributors</span><span>{insights.recent_commit_count} recent commits</span></div><strong className="github-subheading">Top contributors</strong>{insights.top_contributors.map((person) => <a className="github-item" href={person.html_url} target="_blank" rel="noreferrer" key={person.login}><strong>{person.login}</strong><small>{person.contributions} contributions</small></a>)}<strong className="github-subheading">Recent activity</strong>{insights.recent_commits.map((item) => <div className="github-item" key={item.sha}><strong>{item.message}</strong><small>{item.sha.slice(0, 7)} · {item.date ? new Date(item.date).toLocaleString() : ""}</small></div>)}</>}
        {tab === "notifications" && <><div className="github-content-heading"><strong>GitHub notifications</strong></div>{notifications.map((item) => <div className="github-item" key={item.id}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>{item.unread ? "● " : ""}{item.title}</strong><small>{item.repository} · {item.reason}</small></a>{item.unread && <button className="github-read" onClick={() => void run(async () => { await githubApi.markNotificationRead(item.id); setNotifications((old) => old.map((value) => value.id === item.id ? { ...value, unread: false } : value)); })}>Mark read</button>}</div>)}{!notifications.length && !busy && <p className="github-muted">No notifications.</p>}</>}
        {tab === "context" && <><div className="github-content-heading"><strong>Repository AI context</strong><button disabled={!repoContext} onClick={() => void navigator.clipboard.writeText(repoContext)}>Copy context</button></div><p className="github-muted">This bounded source context excludes common secret files. Copy it into the assistant prompt to ask repository questions.</p><pre className="github-log">{repoContext || (busy ? "Loading repository context…" : "No context loaded.")}</pre></>}
        {busy && <span className="github-loading"><LoaderCircle className="spin" size={14} /> Loading</span>}
      </div>
    </>}
  </section>;
}
