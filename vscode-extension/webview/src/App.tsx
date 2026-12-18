import React, { useEffect, useMemo, useRef, useState } from "react";

declare function acquireVsCodeApi(): { postMessage(message: unknown): void };

type BackendState = { state: string; url: string; offlineTestMode: boolean; message?: string };
type Message = { role: "user" | "assistant"; content: string; model?: string; usage?: { total_tokens?: number }; latencyMs?: number };
type ChangeSet = { task_id: string; summary: string; status: string; changes: Array<{ path: string; change_type: string; proposed_content: string; explanation: string; status: string; validation_errors: string[]; additions: number; deletions: number }> };
type WorkspaceFile = { path: string; kind: "file" | "directory"; size: number };
type GitHubAccount = { configured: boolean; connected: boolean; username: string; missing_configuration?: string[]; configuration_error?: string };
type GitHubRepository = { full_name: string; description: string; default_branch: string; private: boolean; html_url: string };
type GitHubWorkItem = { number: number; title: string; body: string; state: string; html_url: string; head?: string; base?: string; draft?: boolean };
const vscode = acquireVsCodeApi();

function escapeHtml(value: string): string {
  return value.replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character] ?? character);
}

function Markdown({ content }: { content: string }): JSX.Element {
  const chunks = content.split(/```([\w-]*)\n?([\s\S]*?)```/g);
  const elements: JSX.Element[] = [];
  for (let index = 0; index < chunks.length; index += 1) {
    if (index % 3 === 0) {
      const text = chunks[index];
      if (text) elements.push(<span key={index} dangerouslySetInnerHTML={{ __html: escapeHtml(text).replace(/\n/g, "<br />") }} />);
    } else if (index % 3 === 2) {
      const code = chunks[index];
      elements.push(<CodeBlock key={index} code={code} language={chunks[index - 1]} />);
    }
  }
  return <>{elements}</>;
}

function CodeBlock({ code, language }: { code: string; language: string }): JSX.Element {
  const copy = async (): Promise<void> => { await navigator.clipboard?.writeText(code); };
  return <div className="code-block"><div className="code-header"><span>{language || "code"}</span><button onClick={() => void copy()}>Copy</button></div><pre><code>{code}</code></pre></div>;
}

export function App(): JSX.Element {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<"ask" | "plan" | "edit">("ask");
  const [activeTab, setActiveTab] = useState<"assistant" | "workspace" | "github">("assistant");
  const [model, setModel] = useState("auto");
  const [backend, setBackend] = useState<BackendState>({ state: "initializing", url: "", offlineTestMode: true });
  const [workspace, setWorkspace] = useState("No workspace selected");
  const [indexing, setIndexing] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [usage, setUsage] = useState<{ model?: string; totalTokens?: number; latencyMs?: number }>({});
  const [files, setFiles] = useState<WorkspaceFile[]>([]);
  const [proposal, setProposal] = useState<ChangeSet>();
  const [originalContentByPath, setOriginalContentByPath] = useState<Record<string, string>>({});
  const [githubAccount, setGithubAccount] = useState<GitHubAccount>();
  const [repositories, setRepositories] = useState<GitHubRepository[]>([]);
  const [selectedRepository, setSelectedRepository] = useState("");
  const [githubItems, setGithubItems] = useState<GitHubWorkItem[]>([]);
  const [githubKind, setGithubKind] = useState<"issues" | "pulls">("issues");
  const [githubTitle, setGithubTitle] = useState("");
  const [githubBody, setGithubBody] = useState("");
  const [githubHead, setGithubHead] = useState("");
  const [githubBase, setGithubBase] = useState("");
  const [notice, setNotice] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const listener = (event: MessageEvent): void => {
      const message = event.data as Record<string, unknown>;
      switch (message.type) {
        case "backend": setBackend(message.status as BackendState); break;
        case "workspace": {
          setWorkspace(message.selected ? String(message.name ?? message.path ?? "Workspace") : String(message.message ?? message.path ?? "No workspace selected"));
          const job = message.indexing as { job_status?: string } | undefined;
          setIndexing(message.selected && job?.job_status && job.job_status !== "completed" ? job.job_status.replaceAll("-", " ") : undefined);
          break;
        }
        case "user": setMessages((current) => [...current, { role: "user", content: String(message.content ?? "") }]); break;
        case "assistant":
          setMessages((current) => [...current, { role: "assistant", content: String(message.content ?? ""), model: String(message.model ?? ""), usage: message.usage as Message["usage"], latencyMs: Number(message.latencyMs ?? 0) }]);
          setUsage({ model: String(message.model ?? ""), totalTokens: Number((message.usage as { total_tokens?: number } | undefined)?.total_tokens ?? 0), latencyMs: Number(message.latencyMs ?? 0) });
          break;
        case "busy": setBusy(Boolean(message.value)); break;
        case "error": setError(String(message.message ?? "Mantis request failed.")); setBusy(false); break;
        case "newChat": setMessages([]); setError(undefined); setUsage({}); setProposal(undefined); setOriginalContentByPath({}); break;
        case "historyLoaded": {
          const conversation = message.conversation as { messages?: Message[] };
          setMessages(conversation.messages ?? []);
          break;
        }
        case "composerContext": setInput((current) => current || `${String(message.value ?? "")}\n`); inputRef.current?.focus(); break;
        case "workspaceData": setFiles((message.files as WorkspaceFile[] | undefined) ?? []); break;
        case "editProposal": setProposal(message.proposal as ChangeSet); if (message.originalContentByPath) setOriginalContentByPath(message.originalContentByPath as Record<string, string>); break;
        case "githubData": {
          const account = message.account as GitHubAccount;
          const values = (message.repositories as GitHubRepository[] | undefined) ?? [];
          setGithubAccount(account); setRepositories(values);
          setSelectedRepository((current) => current || values[0]?.full_name || "");
          break;
        }
        case "githubItems": setGithubKind(message.kind === "pulls" ? "pulls" : "issues"); setGithubItems((message.items as GitHubWorkItem[] | undefined) ?? []); break;
        case "githubNotice": setNotice(String(message.message ?? "")); break;
      }
    };
    window.addEventListener("message", listener);
    vscode.postMessage({ type: "ready" });
    return () => window.removeEventListener("message", listener);
  }, []);

  const statusLabel = useMemo(() => {
    if (backend.state === "connected") return "Connected";
    if (backend.state === "waiting") return "Waiting for backend";
    if (backend.state === "authentication-failed") return "Authentication failed";
    return backend.state.replaceAll("-", " ");
  }, [backend.state]);
  const send = (): void => {
    const text = input.trim();
    if (!text || busy || backend.state !== "connected") return;
    setError(undefined);
    setInput("");
    vscode.postMessage({ type: "send", text, mode, model });
  };
  const keyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); send(); }
  };

  return <main className="app">
    <header className="header">
      <div className="brand"><span className="logo">M</span><strong>Mantis</strong><span className="badge">AI</span></div>
      <div className="header-actions"><button title="Start a new conversation" onClick={() => vscode.postMessage({ type: "newChat" })}>New Chat</button><button title="Conversation history" onClick={() => vscode.postMessage({ type: "history" })}>History</button><button title="Mantis settings" onClick={() => vscode.postMessage({ type: "openSettings" })}>Settings</button></div>
    </header>
    <nav className="feature-tabs" aria-label="Mantis features"><button className={activeTab === "assistant" ? "selected" : ""} onClick={() => setActiveTab("assistant")}>Assistant</button><button className={activeTab === "workspace" ? "selected" : ""} onClick={() => { setActiveTab("workspace"); vscode.postMessage({ type: "workspace", action: "refresh" }); }}>Workspace</button><button className={activeTab === "github" ? "selected" : ""} onClick={() => { setActiveTab("github"); vscode.postMessage({ type: "github", action: "load" }); }}>GitHub</button></nav>
    <section className="status-strip"><span className={backend.state === "connected" ? "dot online" : "dot"} /> <span>{statusLabel}</span><span className="separator">•</span><span>{workspace}</span>{indexing && <span className="status-message">Indexing: {indexing}</span>}{backend.message && backend.state !== "connected" && <span className="status-message" title={backend.message}>{backend.message}</span>}{backend.offlineTestMode && <span className="test-badge">Offline MockProvider</span>}{backend.state !== "connected" && !busy && <button className="retry" onClick={() => vscode.postMessage({ type: "retryConnection" })}>Retry</button>}</section>
    {error && activeTab !== "assistant" && <section className="error" role="alert">{error}<button onClick={() => setError(undefined)}>Dismiss</button></section>}
    {activeTab === "assistant" && <><section className="chat" aria-live="polite">
      {messages.length === 0 && <div className="welcome"><div className="welcome-icon">✦</div><h1>How can Mantis help?</h1><p>Ask about your code, request a plan, or explain a selected section.</p><div className="suggestions"><button onClick={() => setInput("Explain this project simply.")}>Explain this project</button><button onClick={() => setInput("Find the main issue in the current file.")}>Review current file</button></div></div>}
      {messages.map((message, index) => <article className={`message ${message.role}`} key={`${index}-${message.content.slice(0, 12)}`}><div className="message-label">{message.role === "user" ? "You" : "Mantis"}</div><div className="message-body"><Markdown content={message.content} /></div>{message.role === "assistant" && message.model && <div className="message-meta">{message.model}{message.usage?.total_tokens ? ` • ${message.usage.total_tokens} tokens` : ""}</div>}</article>)}
      {busy && <div className="typing"><span /> <span /> <span /> Mantis is thinking…</div>}
      {error && <div className="error" role="alert">{error}<button onClick={() => setError(undefined)}>Dismiss</button></div>}
      {proposal && <section className="proposal"><div className="proposal-title"><strong>{proposal.summary || "Review proposed edits"}</strong><small>{proposal.status}</small></div>{proposal.changes.map((change) => <article className="proposal-change" key={change.path}><div className="proposal-title"><strong>{change.path}</strong><small>+{change.additions} / −{change.deletions}</small></div><p>{change.explanation}</p>{change.validation_errors.length > 0 && <p className="error">{change.validation_errors.join("; ")}</p>}<details><summary>Review before and proposed content</summary><div className="diff-grid"><div><strong>Before</strong><pre>{originalContentByPath[change.path] ?? "(original file unavailable)"}</pre></div><div><strong>Proposed</strong><pre>{change.proposed_content}</pre></div></div></details><div className="proposal-actions"><button onClick={() => vscode.postMessage({ type: "workspace", action: "openFile", path: change.path })}>Open</button>{change.status === "pending" && <><button className="approve" disabled={change.validation_errors.length > 0} onClick={() => vscode.postMessage({ type: "editDecision", taskId: proposal.task_id, decision: "apply", paths: [change.path] })}>Accept</button><button onClick={() => vscode.postMessage({ type: "editDecision", taskId: proposal.task_id, decision: "reject", paths: [change.path] })}>Reject</button></>}</div></article>)}</section>}
    </section>
    <footer className="composer-wrap">
      <div className="composer"><textarea ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={keyDown} placeholder={backend.state === "connected" ? "Message Mantis…" : "Waiting for the backend…"} rows={3} aria-label="Message Mantis" /><div className="composer-toolbar"><div className="selectors"><select value={mode} onChange={(event) => setMode(event.target.value as "ask" | "plan" | "edit")} aria-label="Mode"><option value="ask">Ask</option><option value="plan">Plan</option><option value="edit">Edit (approval)</option></select><select value={model} onChange={(event) => setModel(event.target.value)} aria-label="Model"><option value="auto">Auto</option><option value="haiku">Claude Haiku</option><option value="sonnet">Claude Sonnet</option><option value="opus">Claude Opus</option></select><button className="disabled-control" disabled title="Attachments will be connected in a later phase">Attach</button></div><button className="send" onClick={send} disabled={!input.trim() || busy || backend.state !== "connected"} aria-label="Send message">{busy ? "Stop" : "Send"}</button></div></div>
      <div className="footer-meta"><span>{usage.model ? `${usage.model} • ${usage.totalTokens ?? 0} tokens` : "No request yet"}</span><span>{usage.latencyMs ? `${Math.round(usage.latencyMs)} ms` : ""}</span></div>
    </footer></>}
    {activeTab === "workspace" && <section className="feature-page"><div className="feature-heading"><div><strong>Workspace</strong><small>{workspace}</small></div><button onClick={() => vscode.postMessage({ type: "workspace", action: "refresh" })}>Refresh</button></div><div className="workspace-actions"><button onClick={() => vscode.postMessage({ type: "workspace", action: "explorer" })}>Explorer</button><button onClick={() => vscode.postMessage({ type: "workspace", action: "search" })}>Search</button><button onClick={() => vscode.postMessage({ type: "workspace", action: "scm" })}>Source Control</button><button onClick={() => vscode.postMessage({ type: "workspace", action: "terminal" })}>Terminal</button><button onClick={() => vscode.postMessage({ type: "addSelection" })}>Add selection to chat</button></div><p className="feature-caption">Files indexed by Mantis. VS Code remains the editor and source control workspace.</p><div className="workspace-files">{files.filter((file) => file.kind === "file").slice(0, 250).map((file) => <button key={file.path} onClick={() => vscode.postMessage({ type: "workspace", action: "openFile", path: file.path })}><span>{file.path}</span><small>{file.size.toLocaleString()} B</small></button>)}{!files.length && <p className="feature-caption">No indexed files yet. Refresh after workspace registration.</p>}</div></section>}
    {activeTab === "github" && <section className="feature-page"><div className="feature-heading"><div><strong>GitHub</strong><small>{githubAccount?.connected ? `Connected as ${githubAccount.username}` : githubAccount?.configured ? "Not connected" : "Needs OAuth configuration"}</small></div><button onClick={() => vscode.postMessage({ type: "github", action: "load" })}>Refresh</button></div>{githubAccount?.connected ? <><div className="github-controls"><select value={selectedRepository} onChange={(event) => { setSelectedRepository(event.target.value); setGithubItems([]); }} aria-label="Repository"><option value="">Choose repository</option>{repositories.map((repo) => <option key={repo.full_name} value={repo.full_name}>{repo.full_name}</option>)}</select><button disabled={!selectedRepository} onClick={() => vscode.postMessage({ type: "github", action: "issues", repository: selectedRepository })}>Issues</button><button disabled={!selectedRepository} onClick={() => vscode.postMessage({ type: "github", action: "pulls", repository: selectedRepository })}>Pull requests</button></div>{selectedRepository && <div className="github-create"><strong>New {githubKind === "issues" ? "issue" : "pull request"}</strong><input value={githubTitle} onChange={(event) => setGithubTitle(event.target.value)} placeholder="Title" /><textarea value={githubBody} onChange={(event) => setGithubBody(event.target.value)} placeholder="Description" rows={3} />{githubKind === "pulls" && <div className="github-branches"><input value={githubHead} onChange={(event) => setGithubHead(event.target.value)} placeholder="Head branch" /><input value={githubBase} onChange={(event) => setGithubBase(event.target.value)} placeholder="Base branch" /></div>}<button disabled={!githubTitle.trim() || (githubKind === "pulls" && (!githubHead.trim() || !githubBase.trim()))} onClick={() => { const action = githubKind === "issues" ? "createIssue" : "createPull"; if (!window.confirm(`Create this ${githubKind === "issues" ? "issue" : "pull request"} in ${selectedRepository}?`)) return; vscode.postMessage({ type: "github", action, repository: selectedRepository, title: githubTitle, body: githubBody, head: githubHead, base: githubBase }); setGithubTitle(""); setGithubBody(""); }}>Create {githubKind === "issues" ? "issue" : "pull request"}</button></div>}{githubItems.map((item) => <article className="github-item" key={item.number}><a href={item.html_url} target="_blank" rel="noreferrer"><strong>#{item.number} {item.title}</strong></a><small>{item.state}{item.head ? ` · ${item.head} → ${item.base}` : ""}{item.draft ? " · draft" : ""}</small><p>{item.body.slice(0, 300)}</p></article>)}{!githubItems.length && <p className="feature-caption">Choose a repository, then load its issues or pull requests.</p>}</> : <div className="github-connect"><p>{githubAccount?.configuration_error ?? (githubAccount?.missing_configuration?.length ? `Configure ${githubAccount.missing_configuration.join(", ")} in the backend .env first.` : "Connect your GitHub account to browse repositories, issues, and pull requests." )}</p><button disabled={!githubAccount?.configured} onClick={() => vscode.postMessage({ type: "github", action: "connect" })}>Connect GitHub</button></div>}{notice && <p className="feature-notice">{notice}</p>}</section>}
  </main>;
}
