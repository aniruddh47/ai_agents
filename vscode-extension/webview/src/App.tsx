import React, { useEffect, useMemo, useRef, useState } from "react";

declare function acquireVsCodeApi(): { postMessage(message: unknown): void };

type BackendState = { state: string; url: string; offlineTestMode: boolean; message?: string };
type Message = { role: "user" | "assistant"; content: string; model?: string; usage?: { total_tokens?: number }; latencyMs?: number };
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
  const [mode, setMode] = useState<"ask" | "plan">("ask");
  const [model, setModel] = useState("auto");
  const [backend, setBackend] = useState<BackendState>({ state: "initializing", url: "", offlineTestMode: true });
  const [workspace, setWorkspace] = useState("No workspace selected");
  const [indexing, setIndexing] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [usage, setUsage] = useState<{ model?: string; totalTokens?: number; latencyMs?: number }>({});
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
        case "newChat": setMessages([]); setError(undefined); setUsage({}); break;
        case "historyLoaded": {
          const conversation = message.conversation as { messages?: Message[] };
          setMessages(conversation.messages ?? []);
          break;
        }
        case "composerContext": setInput((current) => current || `${String(message.value ?? "")}\n`); inputRef.current?.focus(); break;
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
    <section className="status-strip"><span className={backend.state === "connected" ? "dot online" : "dot"} /> <span>{statusLabel}</span><span className="separator">•</span><span>{workspace}</span>{indexing && <span className="status-message">Indexing: {indexing}</span>}{backend.message && backend.state !== "connected" && <span className="status-message" title={backend.message}>{backend.message}</span>}{backend.offlineTestMode && <span className="test-badge">Offline MockProvider</span>}{backend.state !== "connected" && !busy && <button className="retry" onClick={() => vscode.postMessage({ type: "retryConnection" })}>Retry</button>}</section>
    <section className="chat" aria-live="polite">
      {messages.length === 0 && <div className="welcome"><div className="welcome-icon">✦</div><h1>How can Mantis help?</h1><p>Ask about your code, request a plan, or explain a selected section.</p><div className="suggestions"><button onClick={() => setInput("Explain this project simply.")}>Explain this project</button><button onClick={() => setInput("Find the main issue in the current file.")}>Review current file</button></div></div>}
      {messages.map((message, index) => <article className={`message ${message.role}`} key={`${index}-${message.content.slice(0, 12)}`}><div className="message-label">{message.role === "user" ? "You" : "Mantis"}</div><div className="message-body"><Markdown content={message.content} /></div>{message.role === "assistant" && message.model && <div className="message-meta">{message.model}{message.usage?.total_tokens ? ` • ${message.usage.total_tokens} tokens` : ""}</div>}</article>)}
      {busy && <div className="typing"><span /> <span /> <span /> Mantis is thinking…</div>}
      {error && <div className="error" role="alert">{error}<button onClick={() => setError(undefined)}>Dismiss</button></div>}
    </section>
    <footer className="composer-wrap">
      <div className="composer"><textarea ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={keyDown} placeholder={backend.state === "connected" ? "Message Mantis…" : "Waiting for the backend…"} rows={3} aria-label="Message Mantis" /><div className="composer-toolbar"><div className="selectors"><select value={mode} onChange={(event) => setMode(event.target.value as "ask" | "plan")} aria-label="Mode"><option value="ask">Ask</option><option value="plan">Plan</option><option value="edit" disabled>Edit (approval)</option><option value="agent" disabled>Agent (approval)</option></select><select value={model} onChange={(event) => setModel(event.target.value)} aria-label="Model"><option value="auto">Auto</option><option value="haiku">Claude Haiku</option><option value="sonnet">Claude Sonnet</option><option value="opus">Claude Opus</option></select><button className="disabled-control" disabled title="Attachments will be connected in a later phase">Attach</button></div><button className="send" onClick={send} disabled={!input.trim() || busy || backend.state !== "connected"} aria-label="Send message">{busy ? "Stop" : "Send"}</button></div></div>
      <div className="footer-meta"><span>{usage.model ? `${usage.model} • ${usage.totalTokens ?? 0} tokens` : "No request yet"}</span><span>{usage.latencyMs ? `${Math.round(usage.latencyMs)} ms` : ""}</span></div>
    </footer>
  </main>;
}
