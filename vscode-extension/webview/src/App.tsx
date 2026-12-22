import React, { useEffect, useMemo, useRef, useState } from "react";

declare function acquireVsCodeApi(): { postMessage(message: unknown): void };

type BackendState = { state: string; url: string; offlineTestMode: boolean; provider?: string; message?: string };
type UsageRecord = Record<string, unknown>;
type UsageSnapshot = {
  active_model_profile?: string; session_cost_usd?: string; daily_cost_usd?: string; total_cost_usd?: string; remaining_demo_budget_usd?: string;
  limits_usd?: Record<string, string>; provider_balance_available?: boolean; estimated_remaining_purchased_credits_usd?: string | null;
  reserved_cost_usd?: string; reconciled_cost_usd?: string; total_requests?: number; successful_requests?: number; failed_requests?: number;
  input_tokens?: number; output_tokens?: number; total_tokens?: number; cache_read_input_tokens?: number; cache_creation_input_tokens?: number;
  average_latency_ms?: number; model_usage?: UsageRecord[]; request_history?: UsageRecord[]; daily_usage?: UsageRecord[];
  session_usage?: UsageRecord; today_usage?: UsageRecord; month_usage?: UsageRecord;
  active_provider?: string; active_provider_live?: boolean; mock_usage_non_billable?: boolean; spending_persistence?: string;
};
type OptimizationSnapshot = { metrics: Record<string, number>; scope: string; source: string; persistence: string; historical: boolean; billable: boolean; runtime_started_at?: string };
type EditProposal = { change_set_id: string; task_id: string; workspace_id: string; conversation_id?: string; instruction: string; summary: string; status: string; changes: Array<{ path: string; change_type: "create" | "modify"; proposed_content: string; additions: number; deletions: number; depends_on: string[]; status: string; validation_status: "valid" | "invalid"; validation_errors: string[] }> };
type PlanningStep = { step_id: string; order: number; title: string; description: string; expected_result: string; file_paths: string[]; proposed_operation: string; dependencies: string[]; risk: string; status: string };
type AgentPlan = { plan_id: string; task_id: string; conversation_id?: string | null; original_request: string; objective: string; scope: string; constraints: string[]; assumptions: string[]; existing_files: string[]; proposed_files: string[]; steps: PlanningStep[]; status: string; revision: number; analysis_summary: string; clarification_question?: string | null; clarification_options: string[]; content_hash: string };
type ExecutionStep = { step_id: string; title: string; status: string; output_summary: string; error?: string | null; proposal_id?: string | null; affected_files: string[] };
type CommandRecord = { command_id: string; execution_id: string; step_id: string; tool_id: string; command: string[]; cwd: string; expected_effects: string; risk: "READ_ONLY" | "PROJECT_MUTATION" | "HIGH_RISK" | "BLOCKED"; can_modify_files: boolean; timeout_seconds: number; payload_hash: string; approval_state: string; execution_state: string; stdout: string; stderr: string; output_truncated: boolean; exit_code?: number | null; error?: string | null };
type ExecutionRecord = { execution_id: string; plan_id: string; status: string; current_step_id?: string | null; steps: ExecutionStep[]; commands?: CommandRecord[]; error?: string | null; logs: string[]; retry_count: number };
type Message = { role: "user" | "assistant"; content: string; proposal?: EditProposal; plan?: AgentPlan; execution?: ExecutionRecord; model?: string; provider?: string; offline?: boolean; responseSource?: string; usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; cache_read_input_tokens?: number; cache_creation_input_tokens?: number }; latencyMs?: number };
type Attachment = { path: string; selection?: string; startLine?: number; endLine?: number; version: number; language: string };
type Mode = "ask" | "plan" | "edit" | "agent";
type ModelOption = { name: string; display_name?: string; alias?: string; provider?: string; model_id?: string; purpose?: string; approved?: boolean };
type LocalUsage = { input: number; output: number; total: number; requests: number; latency: number };

const vscode = acquireVsCodeApi();
const initialLocalUsage: LocalUsage = { input: 0, output: 0, total: 0, requests: 0, latency: 0 };

class WebviewErrorBoundary extends React.Component<{ children: React.ReactNode }, { error?: Error }> {
  state: { error?: Error } = {};

  static getDerivedStateFromError(error: Error): { error: Error } {
    return { error };
  }

  componentDidCatch(error: Error): void {
    vscode.postMessage({ type: "webviewError", message: error.message });
  }

  render(): React.ReactNode {
    if (!this.state.error) return this.props.children;
    return (
      <main className="app webview-error">
        <section role="alert">
          <h1>Mantis could not render this view</h1>
          <p>{this.state.error.message || "An unexpected Webview rendering error occurred."}</p>
          <div className="proposal-actions">
            <button className="primary-action" onClick={() => this.setState({ error: undefined })}>Retry</button>
            <button onClick={() => window.location.reload()}>Reload Mantis</button>
          </div>
        </section>
      </main>
    );
  }
}

function normalizeProposal(value: unknown): EditProposal | undefined {
  if (!value || typeof value !== "object") return undefined;
  const proposal = value as Record<string, unknown>;
  if (typeof proposal.change_set_id !== "string" || typeof proposal.task_id !== "string" || typeof proposal.workspace_id !== "string") return undefined;
  const changes = Array.isArray(proposal.changes) ? proposal.changes : [];
  return {
    change_set_id: proposal.change_set_id,
    task_id: proposal.task_id,
    workspace_id: proposal.workspace_id,
    conversation_id: typeof proposal.conversation_id === "string" ? proposal.conversation_id : undefined,
    instruction: typeof proposal.instruction === "string" ? proposal.instruction : "",
    summary: typeof proposal.summary === "string" ? proposal.summary : "No summary was provided.",
    status: typeof proposal.status === "string" ? proposal.status : "pending",
    changes: changes.map((value) => {
      const change = value && typeof value === "object" ? value as Record<string, unknown> : {};
      return {
        path: typeof change.path === "string" ? change.path : "unknown-file",
        change_type: change.change_type === "modify" ? "modify" : "create",
        proposed_content: typeof change.proposed_content === "string" ? change.proposed_content : "",
        additions: Number.isFinite(Number(change.additions)) ? Number(change.additions) : 0,
        deletions: Number.isFinite(Number(change.deletions)) ? Number(change.deletions) : 0,
        depends_on: Array.isArray(change.depends_on) ? change.depends_on.filter((item): item is string => typeof item === "string") : [],
        status: typeof change.status === "string" ? change.status : "pending",
        validation_status: change.validation_status === "invalid" ? "invalid" : "valid",
        validation_errors: Array.isArray(change.validation_errors) ? change.validation_errors.filter((item): item is string => typeof item === "string") : [],
      };
    }),
  };
}

function MantisMark({ size = 24 }: { size?: number }): JSX.Element {
  return <svg className="mantis-mark" width={size} height={size} viewBox="0 0 256 256" aria-hidden="true">
    <g fill="currentColor" fillRule="evenodd">
      <path d="M157 65C173 58 194 61 210 71l3 31c-18-3-36-9-49-19l-7-18ZM174 70c-7 2-12 7-12 13s7 13 16 16c9 3 18 1 20-5 2-6-4-14-13-19-4-2-8-4-11-5Z" />
      <path d="M154 83 133 92l-29 54 17-9 18-23 17-27Z" />
      <path d="m134 112-15 31 15 16 18-57-7 18Z" />
      <path d="m118 139-94 80 71-35 27-21 17-24Z" />
      <path d="m92 182-48 37 70-25 20-25-16-4Z" />
      <path d="m116 164-31 45-12 31h9l30-38 31 3 17-33-14-15-21 13Z" />
      <path d="m145 151 18-20 48-38-5 37-57 39-21 17-13-14Z" />
      <path d="m202 93 20 31-29 64-2-57Z" />
      <path d="m154 173 22-6 38 69h-9l-42-51-18 8Z" />
    </g>
    <g fill="none" stroke="currentColor" strokeLinecap="round"><path d="M174 67c-11-16-25-28-39-36" strokeWidth="5" /><path d="M188 66c-4-17-10-31-18-43" strokeWidth="5" /></g>
  </svg>;
}

function Icon({ name, size = 16 }: { name: "plus" | "history" | "usage" | "settings" | "send" | "stop" | "chevron" | "close" | "copy" | "refresh" | "more" | "check"; size?: number }): JSX.Element {
  const paths: Record<string, JSX.Element> = {
    plus: <><path d="M8 3v10M3 8h10" /></>, history: <><path d="M3 8a5 5 0 1 0 1.4-3.5" /><path d="M3 3v3h3M8 5v3l2 1" /></>, usage: <><path d="M3 12V7M8 12V3M13 12V5" /><path d="M2 13h12" /></>,
    settings: <><circle cx="8" cy="8" r="2.4" /><path d="m8 1.7.7 1.5 1.5.6 1.6-.5 1 1.1-.7 1.5.6 1.5 1.4.8-.2 1.5-1.6.3-1 1.3.1 1.6-1.4.7-1.1-1.1-1.6.2-1.1 1.2-1.4-.7.2-1.6-1-1.3-1.6-.3-.2-1.5 1.4-.8.6-1.5-.7-1.5 1-1.1 1.6.5 1.5-.6Z" /></>,
    send: <path d="m2 8 12-6-3 12-3.2-4.2Z" />, stop: <rect x="4" y="4" width="8" height="8" rx="1" />, chevron: <path d="m5 6 3 3 3-3" />, close: <><path d="m4 4 8 8M12 4l-8 8" /></>, copy: <><rect x="5" y="5" width="7" height="7" rx="1" /><path d="M3 9V3h6" /></>, refresh: <><path d="M13 5a5 5 0 1 0 1 4" /><path d="M13 2v3h-3" /></>, more: <><circle cx="3" cy="8" r=".7" fill="currentColor" stroke="none" /><circle cx="8" cy="8" r=".7" fill="currentColor" stroke="none" /><circle cx="13" cy="8" r=".7" fill="currentColor" stroke="none" /></>, check: <path d="m3 8 3.2 3.2L13 4" />,
  };
  return <svg className="ui-icon" width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.4" aria-hidden="true">{paths[name]}</svg>;
}

function inlineMarkdown(value: string, keyPrefix: string): JSX.Element[] {
  const tokenPattern = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\((?:https?:\/\/|mailto:)[^)]+\))/g;
  const result: JSX.Element[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  while ((match = tokenPattern.exec(value)) !== null) {
    if (match.index > cursor) result.push(<React.Fragment key={`${keyPrefix}-text-${cursor}`}>{value.slice(cursor, match.index)}</React.Fragment>);
    const token = match[0];
    if (token.startsWith("`") && token.endsWith("`")) result.push(<code key={`${keyPrefix}-code-${match.index}`}>{token.slice(1, -1)}</code>);
    else if (token.startsWith("**")) result.push(<strong key={`${keyPrefix}-strong-${match.index}`}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith("*") && token.endsWith("*")) result.push(<em key={`${keyPrefix}-em-${match.index}`}>{token.slice(1, -1)}</em>);
    else {
      const link = token.match(/^\[([^\]]+)\]\(((?:https?:\/\/|mailto:)[^)]+)\)$/);
      if (link) result.push(<a key={`${keyPrefix}-link-${match.index}`} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a>);
      else result.push(<React.Fragment key={`${keyPrefix}-raw-${match.index}`}>{token}</React.Fragment>);
    }
    cursor = match.index + token.length;
  }
  if (cursor < value.length) result.push(<React.Fragment key={`${keyPrefix}-tail`}>{value.slice(cursor)}</React.Fragment>);
  return result;
}

function markdownTableCells(value: string): string[] {
  return value.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

export function Markdown({ content }: { content: string }): JSX.Element {
  const chunks = content.split(/```([\w-]*)\n?([\s\S]*?)```/g);
  const elements: JSX.Element[] = [];
  for (let index = 0; index < chunks.length; index += 1) {
    if (index % 3 !== 0) {
      if (index % 3 === 2) elements.push(<CodeBlock key={`code-${index}`} code={chunks[index]} language={chunks[index - 1]} />);
      continue;
    }
    const lines = chunks[index].split("\n");
    let line = 0;
    while (line < lines.length) {
      const current = lines[line];
      if (!current.trim()) { line += 1; continue; }
      const heading = current.match(/^(#{1,3})\s+(.+)$/);
      if (heading) { elements.push(<h3 className="markdown-heading" key={`heading-${index}-${line}`}>{inlineMarkdown(heading[2], `heading-${index}-${line}`)}</h3>); line += 1; continue; }
      if (/^\s*>/.test(current)) {
        const quote: string[] = [];
        while (line < lines.length && /^\s*>/.test(lines[line])) { quote.push(lines[line].replace(/^\s*>\s?/, "")); line += 1; }
        elements.push(<blockquote className="markdown-quote" key={`quote-${index}-${line}`}>{inlineMarkdown(quote.join(" "), `quote-${index}-${line}`)}</blockquote>); continue;
      }
      if (/^\s*[-*+]\s+/.test(current)) {
        const items: string[] = [];
        while (line < lines.length && /^\s*[-*+]\s+/.test(lines[line])) { items.push(lines[line].replace(/^\s*[-*+]\s+/, "")); line += 1; }
        elements.push(<ul key={`list-${index}-${line}`}>{items.map((item, itemIndex) => <li key={`${index}-${line}-${itemIndex}`}>{inlineMarkdown(item, `list-${index}-${line}-${itemIndex}`)}</li>)}</ul>); continue;
      }
      if (/^\s*\d+\.\s+/.test(current)) {
        const items: string[] = [];
        while (line < lines.length && /^\s*\d+\.\s+/.test(lines[line])) { items.push(lines[line].replace(/^\s*\d+\.\s+/, "")); line += 1; }
        elements.push(<ol key={`ordered-${index}-${line}`}>{items.map((item, itemIndex) => <li key={`${index}-${line}-${itemIndex}`}>{inlineMarkdown(item, `ordered-${index}-${line}-${itemIndex}`)}</li>)}</ol>); continue;
      }
      if (current.includes("|") && line + 1 < lines.length && /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[line + 1])) {
        const headers = markdownTableCells(current);
        line += 2;
        const rows: string[][] = [];
        while (line < lines.length && lines[line].includes("|") && lines[line].trim()) { rows.push(markdownTableCells(lines[line])); line += 1; }
        elements.push(<div className="markdown-table-wrap" key={`table-${index}-${line}`}><table><thead><tr>{headers.map((cell, cellIndex) => <th key={`head-${index}-${cellIndex}`}>{inlineMarkdown(cell, `head-${index}-${cellIndex}`)}</th>)}</tr></thead><tbody>{rows.map((row, rowIndex) => <tr key={`row-${index}-${rowIndex}`}>{headers.map((_, cellIndex) => <td key={`cell-${index}-${rowIndex}-${cellIndex}`}>{inlineMarkdown(row[cellIndex] ?? "", `cell-${index}-${rowIndex}-${cellIndex}`)}</td>)}</tr>)}</tbody></table></div>); continue;
      }
      const paragraph: string[] = [current]; line += 1;
      while (line < lines.length && lines[line].trim() && !/^(#{1,3})\s|^\s*>|^\s*[-*+]\s+|^\s*\d+\.\s+/.test(lines[line])) { paragraph.push(lines[line]); line += 1; }
      elements.push(<p key={`paragraph-${index}-${line}`}>{inlineMarkdown(paragraph.join(" "), `paragraph-${index}-${line}`)}</p>);
    }
  }
  return <>{elements}</>;
}

function CodeBlock({ code, language }: { code: string; language: string }): JSX.Element {
  const copy = async (): Promise<void> => { await navigator.clipboard?.writeText(code); };
  return <div className="code-block"><div className="code-header"><span>{language || "code"}</span><button className="text-button" onClick={() => void copy()} title="Copy code"><Icon name="copy" size={13} /> Copy</button></div><pre><code>{code}</code></pre></div>;
}

function numberOf(record: UsageRecord | undefined, key: string): number { return Number(record?.[key] ?? 0); }
function cost(value: unknown): string { return typeof value === "string" && value ? `$${Number(value).toFixed(4)}` : "$0.0000"; }
function tokens(value: unknown): string { return Number(value ?? 0).toLocaleString(); }

export function App(): JSX.Element {
  const [messages, setMessages] = useState<Message[]>([]); const [input, setInput] = useState(""); const [mode, setMode] = useState<Mode>("ask"); const [model, setModel] = useState("auto");
  const [backend, setBackend] = useState<BackendState>({ state: "initializing", url: "", offlineTestMode: true }); const [workspace, setWorkspace] = useState("No workspace selected"); const [indexing, setIndexing] = useState<string>();
  const [busy, setBusy] = useState(false); const [error, setError] = useState<string>(); const [usageOpen, setUsageOpen] = useState(false); const [historyOpen, setHistoryOpen] = useState(false); const [settingsOpen, setSettingsOpen] = useState(false); const [modeOpen, setModeOpen] = useState(false); const [modelOpen, setModelOpen] = useState(false);
  const [usageSnapshot, setUsageSnapshot] = useState<UsageSnapshot>(); const [optimizationSnapshot, setOptimizationSnapshot] = useState<OptimizationSnapshot>(); const [localUsage, setLocalUsage] = useState<LocalUsage>(initialLocalUsage); const [models, setModels] = useState<ModelOption[]>([]); const inputRef = useRef<HTMLTextAreaElement>(null);
  const [attachment, setAttachment] = useState<Attachment>();
  const chatRef = useRef<HTMLElement>(null);
  const followLatest = useRef(true);

  useEffect(() => {
    const listener = (event: MessageEvent): void => {
      const message = event.data as Record<string, unknown>;
      switch (message.type) {
        case "backend": setBackend(message.status as BackendState); break;
        case "models": setModels((message.models as ModelOption[]) ?? []); break;
        case "workspace": { setWorkspace(message.selected ? String(message.name ?? message.path ?? "Workspace") : String(message.message ?? "No workspace selected")); const job = message.indexing as { job_status?: string } | undefined; setIndexing(message.selected && job?.job_status && !["completed", "partial", "cancelled", "failed"].includes(job.job_status) ? job.job_status.replaceAll("-", " ") : undefined); break; }
        case "user": setMessages((current) => [...current, { role: "user", content: String(message.content ?? "") }]); break;
        case "assistant": { const responseUsage = message.usage as Message["usage"]; setMessages((current) => [...current, { role: "assistant", content: String(message.content ?? ""), model: String(message.model ?? ""), provider: String(message.provider ?? "configured"), offline: Boolean(message.offline), responseSource: String(message.responseSource ?? "backend"), usage: responseUsage, latencyMs: Number(message.latencyMs ?? 0) }]); if (responseUsage) setLocalUsage((current) => ({ input: current.input + Number(responseUsage.prompt_tokens ?? 0), output: current.output + Number(responseUsage.completion_tokens ?? 0), total: current.total + Number(responseUsage.total_tokens ?? 0), requests: current.requests + 1, latency: Number(message.latencyMs ?? 0) })); break; }
        case "proposal": {
          const proposal = normalizeProposal(message.proposal);
          if (!proposal) { setError("Mantis received an invalid edit proposal. The conversation remains available."); setBusy(false); break; }
          setMessages((current) => { const existing = current.findIndex((item) => item.proposal?.task_id === proposal.task_id); const card = { role: "assistant" as const, content: "", proposal }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } let userIndex = -1; for (let index = current.length - 1; index >= 0; index -= 1) if (current[index].role === "user" && current[index].content === proposal.instruction) { userIndex = index; break; } const next = [...current]; let insertAt = userIndex >= 0 ? userIndex + 1 : next.length; if (userIndex >= 0) { for (let index = userIndex + 1; index < next.length && next[index].role !== "user"; index += 1) if (next[index].role === "assistant") { insertAt = index + 1; break; } } next.splice(insertAt, 0, card); return next; }); setBusy(false); break;
        }
        case "plan": { const plan = message.plan as AgentPlan; setMessages((current) => { const existing = current.findIndex((item) => item.plan?.plan_id === plan.plan_id); const card = { role: "assistant" as const, content: "", plan }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } let userIndex = -1; for (let index = current.length - 1; index >= 0; index -= 1) if (current[index].role === "user" && current[index].content === plan.original_request) { userIndex = index; break; } const next = [...current]; next.splice(userIndex >= 0 ? userIndex + 1 : next.length, 0, card); return next; }); setBusy(false); break; }
        case "execution": { const execution = message.execution as ExecutionRecord; setMessages((current) => { const existing = current.findIndex((item) => item.execution?.execution_id === execution.execution_id); const card = { role: "assistant" as const, content: "", execution }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } const planIndex = current.findIndex((item) => item.plan?.plan_id === execution.plan_id); const next = [...current]; next.splice(planIndex >= 0 ? planIndex + 1 : next.length, 0, card); return next; }); break; }
        case "proposalStatus": { setMessages((current) => current.map((item) => item.proposal?.task_id === message.taskId ? { ...item, content: "", proposal: { ...item.proposal, status: "undone" } } : item)); break; }
        case "usage": setUsageSnapshot(message.snapshot as UsageSnapshot); break;
        case "optimization": setOptimizationSnapshot(message.snapshot as OptimizationSnapshot); break;
        case "usageError": setError(String(message.message ?? "Usage data is unavailable.")); break;
        case "busy": setBusy(Boolean(message.value)); break;
        case "error": setError(String(message.message ?? "Mantis request failed.")); setBusy(false); break;
        case "newChat": setMessages([]); setError(undefined); setLocalUsage(initialLocalUsage); setOptimizationSnapshot(undefined); break;
        case "historyLoaded": followLatest.current = true; setMessages(((message.conversation as { messages?: Message[] }).messages ?? [])); break;
        case "proposalsCleared": setMessages((current) => current.filter((item) => !item.proposal)); break;
        case "composerContext": setInput((current) => current || `${String(message.value ?? "")}\n`); if (message.mode === "edit") setMode("edit"); if (message.attachment) setAttachment(message.attachment as Attachment); inputRef.current?.focus(); break;
        case "attachmentRemoved": setAttachment(undefined); break;
      }
    };
    window.addEventListener("message", listener); vscode.postMessage({ type: "ready" }); return () => window.removeEventListener("message", listener);
  }, []);

  useEffect(() => { if (followLatest.current && chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight; }, [messages, busy, error]);

  const statusLabel = useMemo(() => { if (backend.offlineTestMode && ["connected", "waiting"].includes(backend.state)) return "Offline"; if (backend.state === "connected") return "Connected"; if (backend.state === "waiting") return "Waiting"; if (backend.state === "authentication-failed") return "Auth failed"; return backend.state.replaceAll("-", " "); }, [backend]);
  const effectiveProvider = backend.offlineTestMode || backend.provider === "mock" ? "MockProvider" : (backend.provider ?? "Claude"); const workspaceLabel = workspace.split(/[\\/]/).pop() || workspace; const selectedModel = models.find((item) => item.name === model || item.alias === model); const modeLabel = mode === "ask" ? "Ask" : mode === "plan" ? "Plan" : mode === "edit" ? "Edit" : "Agent";
  const send = (): void => {
    if (busy) {
      vscode.postMessage({ type: "cancelRequest" });
      return;
    }
    const text = input.trim();
    if (!text || backend.state !== "connected") return;
    setError(undefined);
    setInput("");
    setModeOpen(false);
    setModelOpen(false);
    setBusy(true);
    vscode.postMessage({ type: "send", text, mode, model });
  };
  const keyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>): void => { if (event.key === "Escape" && busy) { vscode.postMessage({ type: "cancelRequest" }); return; } if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(); } };
  const refreshUsage = (): void => { setUsageOpen(true); vscode.postMessage({ type: "usage" }); }; const session = usageSnapshot?.session_usage; const month = usageSnapshot?.month_usage; const sessionTokens = backend.offlineTestMode ? localUsage.total : numberOf(session, "total_tokens"); const budgetLimit = Number(usageSnapshot?.limits_usd?.total ?? 0); const budgetUsed = Number(usageSnapshot?.total_cost_usd ?? 0); const budgetPercent = budgetLimit > 0 ? Math.min(100, Math.round((budgetUsed / budgetLimit) * 100)) : 0;

  return <WebviewErrorBoundary><main className="app">
    <header className="header"><div className="brand"><span className="brand-mark"><MantisMark size={22} /></span><strong>Mantis</strong></div><div className="header-actions"><button className="icon-button" title="New chat" aria-label="New chat" onClick={() => vscode.postMessage({ type: "newChat" })}><Icon name="plus" /></button><button className={`icon-button ${historyOpen ? "active" : ""}`} title="Conversation history" aria-label="Conversation history" onClick={() => { setHistoryOpen((value) => !value); setSettingsOpen(false); vscode.postMessage({ type: "history" }); }}><Icon name="history" /></button><button className={`icon-button ${usageOpen ? "active" : ""}`} title="Usage and cost" aria-label="Usage and cost" onClick={refreshUsage}><Icon name="usage" /></button><button className={`icon-button ${settingsOpen ? "active" : ""}`} title="Settings" aria-label="Settings" onClick={() => setSettingsOpen((value) => !value)}><Icon name="settings" /></button></div></header>
    <section className="status-strip" aria-label="Mantis status"><span className={`status-dot ${backend.state === "connected" ? "online" : ""}`} /><span className="status-primary">{statusLabel}</span><span className="status-divider">•</span><span className="workspace-name" title={workspace}>{workspaceLabel}</span>{indexing && <span className="status-indexing">{indexing}…</span>}<span className={`provider-label ${backend.offlineTestMode || backend.provider === "mock" ? "simulated-mode" : "live-mode"}`} role="status" aria-label={backend.offlineTestMode || backend.provider === "mock" ? "Offline simulation. Responses use MockProvider and are not billable." : `Live provider: ${effectiveProvider}`} title={backend.offlineTestMode || backend.provider === "mock" ? "Offline simulation. MockProvider responses are simulated and non-billable." : `Configured provider: ${effectiveProvider}`}>{backend.offlineTestMode || backend.provider === "mock" ? "MockProvider · simulated" : effectiveProvider}</span>{backend.state !== "connected" && !busy && <button className="status-action" onClick={() => vscode.postMessage({ type: "retryConnection" })}>Retry</button>}</section>
    {usageOpen && <UsagePanel snapshot={usageSnapshot} optimization={optimizationSnapshot} localUsage={localUsage} sessionTokens={sessionTokens} budgetPercent={budgetPercent} offline={backend.offlineTestMode || backend.provider === "mock"} onClose={() => { setUsageOpen(false); vscode.postMessage({ type: "usageClosed" }); }} />}
    {settingsOpen && <section className="popover settings-panel" role="dialog" aria-label="Mantis settings"><div className="panel-heading"><strong>Settings</strong><button className="icon-button" aria-label="Close settings" onClick={() => setSettingsOpen(false)}><Icon name="close" /></button></div><div className="settings-row"><span>Provider</span><strong>{effectiveProvider}</strong></div><div className="settings-row"><span>Backend</span><strong>{statusLabel}</strong></div><div className="settings-row"><span>Mode</span><strong>{backend.offlineTestMode ? "Offline testing" : "Configured"}</strong></div><div className="panel-actions"><button onClick={() => vscode.postMessage({ type: "openSettings" })}>Open VS Code settings</button><button onClick={() => vscode.postMessage({ type: "showDiagnostics" })}>Show diagnostics</button></div></section>}
    <section ref={chatRef} className="chat" aria-live="polite" onScroll={(event) => { const element = event.currentTarget; followLatest.current = element.scrollHeight - element.scrollTop - element.clientHeight < 64; }}>
      {messages.length === 0 && <div className="welcome"><div className="welcome-mark"><MantisMark size={42} /></div><h1>What shall we build?</h1><p>Ask questions, explore your code or plan a change.</p><div className="suggestions"><button onClick={() => setInput("Explain this project simply.")}>Explain this project</button><button onClick={() => setInput("Review the current file.")}>Review current file</button><button onClick={() => setInput("Find potential bugs.")}>Find potential bugs</button><button onClick={() => setInput("Plan a new feature.")}>Plan a feature</button></div>{!workspace.startsWith("No workspace") && backend.state === "connected" ? <span className="welcome-hint">{workspaceLabel} is ready</span> : <button className="open-workspace" onClick={() => vscode.postMessage({ type: "selectWorkspace" })}>Open a workspace</button>}</div>}
      {messages.map((message, index) => <article className={`message ${message.role}`} key={`${index}-${message.content.slice(0, 12)}`}><div className="message-label">{message.role === "user" ? "You" : <><span className="message-mark"><MantisMark size={13} /></span> Mantis</>}</div>{!message.proposal && !message.plan && !message.execution && message.content && <div className="message-body"><Markdown content={message.content} /></div>}{message.proposal && <ProposalCard proposal={message.proposal} />}{message.plan && <AgentPlanCard plan={message.plan} />}{message.execution && <ExecutionCard execution={message.execution} />}{message.role === "assistant" && message.model && <div className="message-meta">{message.offline ? `Simulated ${tokens(message.usage?.total_tokens)} tokens · $0.00` : `${message.provider || "Provider"} · ${message.model} · ${tokens(message.usage?.total_tokens)} tokens`}{message.latencyMs ? ` · ${Math.round(message.latencyMs)} ms` : ""}</div>}</article>)}
      {busy && <div className="typing" role="status"><span /><span /><span /> Mantis is thinking{chr(0x2026)}</div>}{error && <div className="error" role="alert">{error}<button className="text-button" onClick={() => setError(undefined)}>Dismiss</button></div>}
    </section>
    <footer className="composer-wrap">{attachment && <div className="attachment-chip" title={attachment.selection ? `${attachment.path} · Lines ${(attachment.startLine ?? 0) + 1}–${(attachment.endLine ?? attachment.startLine ?? 0) + 1}` : attachment.path}><span>{attachment.path}{attachment.selection ? ` · Lines ${(attachment.startLine ?? 0) + 1}–${(attachment.endLine ?? attachment.startLine ?? 0) + 1}` : ""}</span><button aria-label="Remove code attachment" onClick={() => vscode.postMessage({ type: "removeAttachment" })}>×</button></div>}<div className="composer"><textarea ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={keyDown} placeholder={backend.state === "connected" ? "Ask Mantis anything…" : "Waiting for the backend…"} rows={2} aria-label="Ask Mantis anything" /><div className="composer-toolbar"><div className="composer-left"><button className="toolbar-button" title="Add the active selection" aria-label="Add selection" onClick={() => vscode.postMessage({ type: "addSelection" })}><Icon name="plus" /></button><Selector open={modeOpen} setOpen={setModeOpen} label={modeLabel} items={[{ value: "ask", label: "Ask", description: "Understand and explain" }, { value: "plan", label: "Plan", description: "Create a plan" }, { value: "edit", label: "Edit · approval required", description: "Review before files change" }, { value: "agent", label: "Agent", description: "Planning only · execution arrives in Phase 1.4B" }]} onSelect={(value) => setMode(value as Mode)} /></div><div className="composer-right"><Selector open={modelOpen} setOpen={setModelOpen} label={selectedModel?.display_name ?? (model === "auto" ? "Auto" : model === "haiku" ? "Claude Haiku" : model === "sonnet" ? "Claude Sonnet" : "Claude Opus")} items={(models.length ? models : [{ name: "auto", display_name: "Auto", purpose: "Automatic routing" }, { name: "haiku", display_name: "Claude Haiku", purpose: "Lightweight tasks" }, { name: "sonnet", display_name: "Claude Sonnet", purpose: "General development" }, { name: "opus", display_name: "Claude Opus", purpose: "Complex reasoning", approved: false }]).map((item) => ({ value: item.alias ?? item.name, label: item.display_name ?? item.name, description: item.purpose ?? "Model profile", disabled: item.name === "opus" && item.approved === false }))} onSelect={setModel} /><button className="toolbar-button usage-mini" title="Usage and cost" aria-label="Usage and cost" onClick={refreshUsage}><Icon name="usage" /></button><button className={`send-button ${busy ? "stop" : ""}`} onClick={send} disabled={busy ? false : (!input.trim() || backend.state !== "connected")} aria-label={busy ? "Stop" : "Send"}>{busy ? <Icon name="stop" /> : <Icon name="send" />}</button></div></div></div><div className="composer-meta"><span>{mode === "edit" ? "File changes require your approval" : mode === "agent" ? "Agent planning only · no files or commands will run" : `Mode: ${modeLabel}`}</span><span title="Context window usage is unavailable until the backend provides a verified estimate">Context —</span></div></footer>
  </main></WebviewErrorBoundary>;
}

export function AgentPlanCard({ plan }: { plan: AgentPlan }): JSX.Element {
  const [expanded, setExpanded] = useState<string>();
  const [editing, setEditing] = useState(false);
  const [instruction, setInstruction] = useState("");
  const pending = ["AWAITING_APPROVAL", "REVISION_REQUESTED"].includes(plan.status);
  const send = (action: "approve" | "reject" | "cancel" | "modify"): void => {
    if (action === "modify") {
      if (!instruction.trim()) return;
      vscode.postMessage({ type: "planAction", action, planId: plan.plan_id, instruction: instruction.trim() });
      setInstruction("");
      setEditing(false);
      return;
    }
    vscode.postMessage({ type: "planAction", action, planId: plan.plan_id });
  };
  const statusLabel = plan.status === "APPROVED_PENDING_EXECUTION" ? "Plan approved · execution requires a separate start" : plan.status === "NEEDS_CLARIFICATION" ? "Clarification needed" : plan.status.replaceAll("_", " ");
  return <section className="plan-card" aria-label="Agent implementation plan">
    <div className="plan-card-heading"><strong>Implementation plan</strong><span className={`plan-status ${pending ? "pending" : ""}`}>{statusLabel}</span></div>
    <h3>{plan.objective}</h3>
    {plan.clarification_question ? <p className="plan-clarification">{plan.clarification_question}</p> : <>
      <small>{plan.steps.length} steps · {plan.existing_files.length + plan.proposed_files.length} identified files · revision {plan.revision}</small>
      <div className="plan-steps">{plan.steps.map((step) => <button className="plan-step" key={step.step_id} onClick={() => setExpanded(expanded === step.step_id ? undefined : step.step_id)}><span className="plan-step-number">{step.order}</span><span><strong>{step.title}</strong>{expanded === step.step_id && <small>{step.description}<br />Expected: {step.expected_result}</small>}</span></button>)}</div>
      {(plan.existing_files.length > 0 || plan.proposed_files.length > 0) && <div className="plan-files"><strong>Affected evidence</strong>{plan.existing_files.slice(0, 8).map((path) => <span key={`existing-${path}`}>M {path}</span>)}{plan.proposed_files.map((path) => <span key={`new-${path}`}>+ {path}</span>)}</div>}
      <small className="plan-boundary">Planning only: execution is controlled step-by-step. File changes still require explicit Edit approval; terminal tools are unavailable.</small>
      {pending && <div className="proposal-actions"><button className="primary-action" onClick={() => send("approve")}>Approve plan</button><button onClick={() => setEditing((value) => !value)} aria-expanded={editing}>Modify</button><button onClick={() => send("reject")}>Reject</button><button className="subtle-action" onClick={() => send("cancel")}>Cancel</button></div>}
      {plan.status === "APPROVED_PENDING_EXECUTION" && <div className="proposal-actions"><button className="primary-action" onClick={() => vscode.postMessage({ type: "executionAction", action: "start", planId: plan.plan_id })}>Start execution</button><span className="plan-boundary">No file is changed until its proposal is approved.</span></div>}
      {pending && editing && <div className="plan-editor"><label htmlFor={`plan-edit-${plan.plan_id}`}>How should this plan change?</label><textarea id={`plan-edit-${plan.plan_id}`} value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="For example: only change the frontend and add tests." rows={3} /><div className="plan-editor-actions"><button className="primary-action" disabled={!instruction.trim()} onClick={() => send("modify")}>Apply revision request</button><button className="subtle-action" onClick={() => { setEditing(false); setInstruction(""); }}>Close</button></div></div>}
    </>}
  </section>;
}

export function ExecutionCard({ execution }: { execution: ExecutionRecord }): JSX.Element {
  const completed = execution.steps.filter((step) => step.status === "COMPLETED").length;
  const activeStep = execution.steps.find((step) => step.step_id === execution.current_step_id);
  const terminal = ["COMPLETED", "FAILED", "BLOCKED", "CANCELLED"].includes(execution.status);
  const control = (action: "pause" | "resume" | "cancel" | "retry"): void => vscode.postMessage({ type: "executionAction", action, executionId: execution.execution_id });
  return <section className="execution-card" aria-label="Agent execution status">
    <div className="plan-card-heading"><strong>Agent execution</strong><span className={`plan-status ${terminal ? "" : "pending"}`}>{execution.status.replaceAll("_", " ")}</span></div>
    <small>{completed} of {execution.steps.length} steps completed · {execution.execution_id.slice(0, 8)}</small>
    {activeStep && <p className="execution-current">Current step: <strong>{activeStep.title}</strong></p>}
    <div className="execution-steps">{execution.steps.map((step) => <div className="execution-step" key={step.step_id}><span className={`execution-step-dot ${step.status.toLowerCase()}`} /> <span>{step.title}</span><small>{step.status.replaceAll("_", " ")}</small>{step.error && <p>{step.error}</p>}{step.output_summary && <p>{step.output_summary}</p>}</div>)}</div>
    {(execution.commands ?? []).map((command) => <CommandApprovalCard key={command.command_id} command={command} />)}
    {execution.error && <p className="execution-error">{execution.error}</p>}
    <div className="proposal-actions">{execution.status === "PAUSED" && <button className="primary-action" onClick={() => control("resume")}>Resume</button>}{["RUNNING", "READY", "WAITING_FOR_APPROVAL"].includes(execution.status) && <button onClick={() => control("pause")}>Pause</button>}{!terminal && <button className="subtle-action" onClick={() => control("cancel")}>Cancel</button>}{["FAILED", "BLOCKED"].includes(execution.status) && <button className="primary-action" onClick={() => control("retry")}>Retry step</button>}</div>
  </section>;
}

function CommandApprovalCard({ command }: { command: CommandRecord }): JSX.Element {
  const pending = command.approval_state === "PENDING" && command.execution_state === "NOT_STARTED";
  const decide = (action: "approve" | "reject" | "cancel" | "retry"): void => vscode.postMessage({ type: "commandAction", action, commandId: command.command_id, payloadHash: command.payload_hash, confirmHighRisk: command.risk === "HIGH_RISK" });
  const output = [command.stdout, command.stderr].filter(Boolean).join("\n");
  return <section className="command-card" aria-label={`Command ${command.tool_id}`}>
    <div className="plan-card-heading"><strong>Tool approval</strong><span className={`plan-status ${pending ? "pending" : ""}`}>{command.execution_state.replaceAll("_", " ")}</span></div>
    <code className="command-line">{command.command.join(" ")}</code>
    <dl className="command-details"><div><dt>Directory</dt><dd title={command.cwd}>{command.cwd}</dd></div><div><dt>Risk</dt><dd>{command.risk}</dd></div><div><dt>Effects</dt><dd>{command.expected_effects}</dd></div><div><dt>Timeout</dt><dd>{command.timeout_seconds}s · {command.can_modify_files ? "may write project files" : "read-only"}</dd></div></dl>
    {pending && <div className="proposal-actions"><button className="primary-action" onClick={() => decide("approve")} disabled={command.risk === "BLOCKED"}>Approve{command.risk === "HIGH_RISK" ? " high-risk command" : ""}</button><button onClick={() => decide("reject")}>Reject</button><button className="subtle-action" onClick={() => decide("cancel")}>Cancel</button></div>}
    {!pending && ["FAILED", "TIMED_OUT", "INTERRUPTED", "CANCELLED"].includes(command.execution_state) && <div className="proposal-actions"><button className="primary-action" onClick={() => decide("retry")}>Retry requires approval</button></div>}
    {command.exit_code !== undefined && command.exit_code !== null && <small className="command-result">Exit code {command.exit_code}</small>}
    {command.error && <p className="execution-error">{command.error}</p>}
    {output && <pre className="command-output">{output}</pre>}
    {command.output_truncated && <small className="command-truncated">Output truncated for safety.</small>}
  </section>;
}

export function ProposalCard({ proposal }: { proposal: EditProposal }): JSX.Element {
  const minus = "\u2212";
  const send = (action: string, path?: string): void => vscode.postMessage({ type: "editAction", action, taskId: proposal.task_id, proposalId: proposal.change_set_id, path });
  const changes = Array.isArray(proposal.changes) ? proposal.changes : [];
  const pendingChanges = changes.filter((item) => item.status === "pending");
  const appliedChanges = changes.filter((item) => item.status === "applied");
  const rejectedChanges = changes.filter((item) => item.status === "rejected");
  const undoneChanges = changes.filter((item) => item.status === "undone");
  const total = (items: typeof proposal.changes): { additions: number; deletions: number } => items.reduce((sum, item) => ({ additions: sum.additions + item.additions, deletions: sum.deletions + item.deletions }), { additions: 0, deletions: 0 });
  const pending = pendingChanges.length > 0 && proposal.status !== "conflict";
  const byPath = new Map(changes.map((item) => [item.path, item]));
  const dependencyGuidance = pendingChanges.flatMap((item) => { const required = (Array.isArray(item.depends_on) ? item.depends_on : []).filter((path) => byPath.get(path)?.status !== "applied"); if (!required.length) return []; const names = required.length > 1 ? `${required.slice(0, -1).join(", ")} and ${required[required.length - 1]}` : required[0]; return [`Accept ${names} before accepting ${item.path}.`]; });
  const summaryText = typeof proposal.summary === "string" ? proposal.summary : "No summary was provided.";
  const failedRollback = proposal.status === "conflict" || summaryText.toLowerCase().includes("rollback") || summaryText.toLowerCase().includes("restore failed");
  const heading = failedRollback || proposal.status === "conflict" ? "Changes need review" : proposal.status === "rejected" ? "Changes rejected" : proposal.status === "undone" ? "Changes reverted" : undoneChanges.length > 0 ? "Some changes reverted" : appliedChanges.length > 0 && (pendingChanges.length > 0 || rejectedChanges.length > 0) ? "Some changes applied" : proposal.status === "applied" ? "Changes applied" : "Proposed changes";
  const appliedTotal = total(appliedChanges);
  const allTotal = total(changes);
  const summary = failedRollback ? summaryText : proposal.status === "undone" ? "Original files restored." : proposal.status === "rejected" && appliedChanges.length === 0 ? "No files were modified." : undoneChanges.length > 0 && pendingChanges.length > 0 ? `${undoneChanges.length} file${undoneChanges.length === 1 ? "" : "s"} reverted · ${pendingChanges.length} pending` : appliedChanges.length > 0 && pendingChanges.length > 0 ? `${appliedChanges.length} applied, ${pendingChanges.length} pending · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : appliedChanges.length > 0 && rejectedChanges.length > 0 ? `${appliedChanges.length} applied, ${rejectedChanges.length} rejected · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : appliedChanges.length > 0 ? `${appliedChanges.length} of ${changes.length} files applied · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : `${changes.length} file${changes.length === 1 ? "" : "s"} · +${allTotal.additions} ${minus}${allTotal.deletions}`;
  const firstPending = pendingChanges[0];
  return <section className="proposal-card" aria-label="Proposed file changes">
    <strong className="proposal-heading">{heading}</strong><small className="proposal-summary">{summary}</small>
    {summaryText && pending && <p className="proposal-description">{summaryText}</p>}
    {changes.map((change) => <div className="proposal-file" key={change.path}>
      <div className="proposal-file-row"><span className={`proposal-operation ${change.change_type === "create" ? "create" : "modify"}`} aria-label={change.change_type === "create" ? "Added file" : "Modified file"}>{change.status === "applied" ? <Icon name="check" size={12} /> : change.change_type === "create" ? "A" : "M"}</span><button className="proposal-path" title={`Open diff for ${change.path}`} aria-label={`Open diff for ${change.path}`} onClick={() => send("preview", change.path)}>{change.path}</button><small className="proposal-line-count">+{change.additions} {minus}{change.deletions}</small>{proposal.status !== "conflict" && change.status === "pending" && change.validation_status === "valid" && <span className="proposal-row-actions"><button className="proposal-icon-action" title={`Accept ${change.path}`} aria-label={`Accept ${change.path}`} onClick={() => send("accept", change.path)}><Icon name="check" size={12} /></button><button className="proposal-icon-action reject" title={`Reject ${change.path}`} aria-label={`Reject ${change.path}`} onClick={() => send("reject", change.path)}><Icon name="close" size={12} /></button></span>}</div>
      {(Array.isArray(change.depends_on) ? change.depends_on : []).length > 0 && <small className="proposal-dependencies">Requires {(Array.isArray(change.depends_on) ? change.depends_on : []).join(", ")}</small>}
      {change.status !== "pending" && <small className={`proposal-state ${change.status}`}>{change.status === "applied" ? "Applied" : change.status === "undone" ? "Reverted" : change.status === "rejected" ? "Rejected" : change.status === "conflict" ? "Conflict - review required" : change.status}</small>}
      {proposal.status === "conflict" && change.status === "pending" && <small className="proposal-state conflict">Blocked until recovery is reviewed</small>}
      {(Array.isArray(change.validation_errors) ? change.validation_errors : []).length > 0 && <small className="proposal-error">{(Array.isArray(change.validation_errors) ? change.validation_errors : []).join("; ")}</small>}
    </div>)}
    {dependencyGuidance.length > 0 && pending && <p className="proposal-guidance" role="status">{dependencyGuidance.join(" ")} Use Accept All to approve the complete proposal.</p>}
    {failedRollback && <p className="proposal-error" role="alert">Some files may need manual recovery. Review the error details before continuing.</p>}
    {pending && <div className="proposal-actions">{firstPending && <button onClick={() => send("preview", firstPending.path)}>Review</button>}<button className="primary-action" onClick={() => send("acceptAll")}>Accept All</button><button onClick={() => send("rejectAll")}>Reject All</button><button className="subtle-action" onClick={() => send("cancel")}>Cancel</button></div>}
    {appliedChanges.length > 0 && proposal.status !== "conflict" && <div className="proposal-actions"><button onClick={() => send("undo")}>Undo</button></div>}
    {rejectedChanges.length > 0 && appliedChanges.length > 0 && <small className="proposal-state">{rejectedChanges.length} file{rejectedChanges.length === 1 ? "" : "s"} rejected; applied files are listed above.</small>}
  </section>;
}

function Selector({ open, setOpen, label, items, onSelect }: { open: boolean; setOpen: (value: boolean) => void; label: string; items: Array<{ value: string; label: string; description: string; disabled?: boolean }>; onSelect: (value: string) => void }): JSX.Element { return <div className="selector-wrap"><button className="selector-button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>{label}<Icon name="chevron" size={13} /></button>{open && <div className="selector-menu" role="menu">{items.map((item) => <button key={item.value} role="menuitem" disabled={item.disabled} onClick={() => { onSelect(item.value); setOpen(false); }}><span>{item.label}</span><small>{item.description}</small></button>)}</div>}</div>; }

function UsagePanel({ snapshot, optimization, localUsage, sessionTokens, budgetPercent, offline, onClose }: { snapshot?: UsageSnapshot; optimization?: OptimizationSnapshot; localUsage: LocalUsage; sessionTokens: number; budgetPercent: number; offline: boolean; onClose: () => void }): JSX.Element {
  const modelUsage = snapshot?.model_usage ?? [];
  const daily = snapshot?.daily_usage ?? [];
  const month = snapshot?.month_usage;
  const values = optimization?.metrics ?? {};
  const percent = Number(values.optimization_percentage ?? 0);
  const utilization = Number(values.context_utilization_percentage ?? 0);
  return <section className="usage-panel" role="dialog" aria-label="Usage and cost dashboard">
    <div className="panel-heading"><div><strong>Usage & cost</strong><small>Runtime estimates and recorded provider ledger</small></div><button className="icon-button" aria-label="Close usage" onClick={onClose}><Icon name="close" /></button></div>
    <div className="usage-notice">{offline ? `Offline MockProvider | ${tokens(localUsage.total)} simulated tokens | non-billable` : "Provider reported usage and runtime estimates are shown separately."}</div>
    <section className="usage-section"><h2>Token optimization</h2>
      <div className="metric-grid">
        <Metric label="Estimated original input" value={tokens(values.estimated_input_before)} />
        <Metric label="Estimated optimized input" value={tokens(values.estimated_input_after)} />
        <Metric label="Net input saved (negative = added)" value={tokens(values.estimated_tokens_saved)} />
        <Metric label="Optimization" value={`${percent.toFixed(2)}%`} />
        <Metric label="Conversation compression" value={tokens(values.conversation_tokens_saved)} />
        <Metric label="Tool-output net saved (negative = added)" value={tokens(values.tool_output_tokens_saved)} />
        <Metric label="Workspace context added" value={tokens(values.context_tokens_added)} />
        <Metric label="Net estimated input change" value={tokens(values.net_estimated_tokens_change)} detail="Positive means more tokens sent after fitting." />
        <Metric label="Duplicate context removed" value={tokens(values.duplicate_context_tokens_removed)} />
        <Metric label="Truncated content" value={`${tokens(values.truncated_tokens)} tokens`} />
        <Metric label="Model requests / retries" value={`${tokens(values.model_requests)} / ${tokens(values.provider_retries)}`} />
      </div>
      <div className="budget-line"><span>Estimated input reduction</span><strong>{percent.toFixed(2)}%</strong></div>
      <div className="progress-track"><span style={{ width: `${Math.max(0, Math.min(100, percent))}%` }} /></div>
      {Number(values.context_capacity) > 0 && <>
        <div className="budget-line"><span>Measured context utilization</span><strong>{utilization.toFixed(2)}%</strong></div>
        <div className="progress-track"><span style={{ width: `${Math.max(0, Math.min(100, utilization))}%` }} /></div>
      </>}
      <small className="metric-source">{optimization ? `Estimated | ${optimization.persistence.replaceAll("_", " ")} | since ${optimization.runtime_started_at ?? "runtime start"}` : "Runtime estimates unavailable"}</small>
    </section>
    <section className="usage-section"><h2>API usage</h2><div className="metric-grid">
      <Metric label="Input tokens" value={tokens(snapshot?.input_tokens)} />
      <Metric label="Output tokens" value={tokens(snapshot?.output_tokens)} />
      <Metric label="Total tokens" value={tokens(snapshot?.total_tokens)} />
      <Metric label="Cache creation tokens" value={tokens(snapshot?.cache_creation_input_tokens)} />
      <Metric label="Cache read tokens" value={tokens(snapshot?.cache_read_input_tokens)} />
      <Metric label="Recorded requests" value={tokens(snapshot?.total_requests)} />
      <Metric label="Recorded failures" value={tokens(snapshot?.failed_requests)} />
      <Metric label="Current view tokens" value={tokens(sessionTokens)} detail={offline ? "MockProvider simulation" : "Provider ledger session"} />
      <Metric label="Recorded cost" value={cost(snapshot?.total_cost_usd)} />
      <Metric label="Last response latency" value={localUsage.latency ? `${Math.round(localUsage.latency)} ms` : "Unavailable"} />
    </div>
      {modelUsage.length > 0 ? <div className="usage-list">{modelUsage.map((item, index) => <div className="usage-list-row" key={`${String(item.model_id)}-${index}`}><span>{String(item.model_id ?? "Unknown model")}</span><span>{tokens(item.input_tokens)} in | {tokens(item.output_tokens)} out | {tokens(item.total_tokens)} total</span><span>{cost(item.cost_usd)}</span></div>)}</div> : <p className="empty-note">{offline ? "Offline usage above is simulated; no billable provider request was made." : "No provider-reported usage is recorded."}</p>}
      <small className="metric-source">Persistent provider ledger totals are historical. MockProvider usage is simulated and non-billable.</small>
    </section>
    <section className="usage-section"><h2>Spending</h2>
      <div className="metric-grid">
        <Metric label="Ledger session spending" value={cost(snapshot?.session_cost_usd)} />
        <Metric label="Daily spending" value={cost(snapshot?.daily_cost_usd)} />
        <Metric label="Monthly spending" value={cost(String(month?.cost_usd ?? "0"))} />
        <Metric label="Configured spending limit" value={snapshot?.limits_usd?.total ? cost(snapshot.limits_usd.total) : "Unavailable"} />
      </div>
      <div className="budget-line"><span>Authorized budget used</span><strong>{budgetPercent}%</strong></div>
      <div className="progress-track"><span style={{ width: `${budgetPercent}%` }} /></div>
      <div className="budget-line muted"><span>Remaining authorized budget</span><strong>{snapshot?.remaining_demo_budget_usd ? cost(snapshot.remaining_demo_budget_usd) : "Unavailable"}</strong></div>
      <div className="budget-line muted"><span>Reserved / reconciled cost</span><span>{cost(snapshot?.reserved_cost_usd)} / {cost(snapshot?.reconciled_cost_usd)}</span></div>
      <small className="metric-source">Spending values come from the persistent provider ledger, not optimization estimates.</small>
    </section>
    <section className="usage-section"><h2>Daily history</h2>{daily.length ? <div className="daily-bars">{daily.slice(0, 7).map((item, index) => <div className="daily-bar" key={`${String(item.day)}-${index}`}><span style={{ height: `${Math.max(8, Math.min(100, Number(item.total_tokens ?? 0) / Math.max(1, Number(daily[0].total_tokens ?? 1)) * 100))}%` }} /><small>{String(item.day ?? "")}</small></div>)}</div> : <p className="empty-note">No historical provider requests recorded.</p>}</section>
  </section>;
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }): JSX.Element { return <div className="metric"><small>{label}</small><strong>{value}</strong>{detail && <span>{detail}</span>}</div>; }
