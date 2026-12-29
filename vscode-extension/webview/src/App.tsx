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
  provider_status?: Record<string, { provider?: string; model_id?: string; updated_at?: string; rate_limits?: Record<string, string> }>;
};
type OptimizationSnapshot = { metrics: Record<string, number>; scope: string; source: string; persistence: string; historical: boolean; billable: boolean; runtime_started_at?: string };
type EditProposal = { change_set_id: string; task_id: string; workspace_id: string; conversation_id?: string; instruction: string; summary: string; status: string; changes: Array<{ path: string; change_type: "create" | "modify" | "delete"; proposed_content: string; additions: number; deletions: number; depends_on: string[]; status: string; validation_status: "valid" | "invalid"; validation_errors: string[] }> };
type PlanningStep = { step_id: string; order: number; title: string; description: string; expected_result: string; file_paths: string[]; proposed_operation: string; dependencies: string[]; risk: string; status: string };
type AgentPlan = { plan_id: string; task_id: string; conversation_id?: string | null; original_request: string; objective: string; scope: string; constraints: string[]; assumptions: string[]; existing_files: string[]; proposed_files: string[]; steps: PlanningStep[]; status: string; revision: number; analysis_summary: string; clarification_question?: string | null; clarification_options: string[]; content_hash: string };
type ExecutionStep = { step_id: string; title: string; status: string; output_summary: string; error?: string | null; proposal_id?: string | null; affected_files: string[] };
type CommandRecord = { command_id: string; execution_id: string; step_id: string; tool_id: string; command: string[]; cwd: string; expected_effects: string; risk: "READ_ONLY" | "PROJECT_MUTATION" | "HIGH_RISK" | "BLOCKED"; can_modify_files: boolean; timeout_seconds: number; payload_hash: string; approval_state: string; execution_state: string; stdout: string; stderr: string; output_truncated: boolean; exit_code?: number | null; error?: string | null };
type ExecutionRecord = { execution_id: string; plan_id: string; status: string; current_step_id?: string | null; steps: ExecutionStep[]; commands?: CommandRecord[]; error?: string | null; logs: string[]; retry_count: number };
type ContextItem = { id: string; source: string; path?: string | null; line_start?: number | null; line_end?: number | null; chars?: number; score?: number | null; reasons?: string[] };
type ContextManifest = { items?: ContextItem[] };
type PromptSuggestion = { request_id: string; original_prompt: string; understanding: string; suggested_prompt: string; changed: boolean };
type EditorContext = { language?: string; path?: string; hasSelection?: boolean };
type LivePromptSuggestion = { original: string; text: string; reason: string; mode: Mode };
type Message = { role: "user" | "assistant"; content: string; proposal?: EditProposal; plan?: AgentPlan; execution?: ExecutionRecord; model?: string; provider?: string; offline?: boolean; responseSource?: string; usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; cache_read_input_tokens?: number; cache_creation_input_tokens?: number }; latencyMs?: number; terminalAttachment?: { command: string; exitCode?: number }; systemMessage?: boolean; context?: ContextManifest };
type ConversationSummary = { conversation_id: string; title: string; workspace_id?: string | null; created_at: string; updated_at: string };
type TerminalDiagnostics = { build?: string; enabled?: boolean; startEvents?: number; endEvents?: number; startListenerAttached?: boolean; endListenerAttached?: boolean; integrationListenerAttached?: boolean; listenerRegistration?: string; shellIntegrationAvailable?: boolean; capturedCommands?: number; fallbackAttempts?: number; fallbackCaptured?: number; lastFilterReason?: string; lastCwd?: string; lastWorkspace?: string; currentWorkspace?: string; activeTerminalName?: string; lastReadTerminal?: string; lastCaptureMethod?: string; lastClipboardRestoreSucceeded?: boolean; payload_output?: boolean; payload_ref?: boolean; payload_command?: boolean };
type Attachment = { path: string; selection?: string; startLine?: number; endLine?: number; version: number; language: string };
type Mode = "auto" | "ask" | "plan" | "edit" | "agent";
type ModelOption = { name: string; display_name?: string; alias?: string; provider?: string; model_id?: string; purpose?: string; approved?: boolean };
type LocalUsage = { input: number; output: number; total: number; requests: number; latency: number };

const vscode = acquireVsCodeApi();
const initialLocalUsage: LocalUsage = { input: 0, output: 0, total: 0, requests: 0, latency: 0 };

export function buildLivePromptSuggestion(prompt: string, mode: Mode): LivePromptSuggestion | undefined {
  const original = prompt.trim();
  const normalized = original.replace(/\s+/g, " ");
  if (!normalized) return undefined;
  const finish = (suggested: string, reason: string): LivePromptSuggestion => {
    const text = suggested.trim() || normalized;
    return {
      original,
      text,
      reason,
      mode,
    };
  };

  if (/^(?:please\s+)?(?:open|view|preview|launch)\b/i.test(normalized)) {
    return finish(normalized, "This is a direct action request; Mantis can follow it as written.");
  }

  if (/\b(login|log in|sign[- ]?in|authentication)\b.*\b(page|screen|form)\b|\b(page|screen|form)\b.*\b(login|log in|sign[- ]?in|authentication)\b/i.test(normalized)) {
    if (/responsive/i.test(normalized) && /e-?mail/i.test(normalized) && /password/i.test(normalized) && /validat/i.test(normalized) && /error|feedback/i.test(normalized)) return finish(normalized, "Your login page request already includes the main requirements.");
    const loginTask = mode === "plan"
      ? "Plan a responsive login page with email and password fields, accessible labels, input validation, and clear error messages."
      : mode === "ask"
        ? "Provide code for a responsive login page with email and password fields, accessible labels, input validation, and clear error messages."
        : mode === "agent"
          ? "Build a responsive login page with email and password fields, accessible labels, input validation, and clear error messages. Keep the changes reviewable."
          : "Create a responsive login page with email and password fields, accessible labels, input validation, and clear error messages.";
    return finish(loginTask, "Adds concrete login form details while keeping your page request.");
  }

  if (/\bpython\b/i.test(normalized) && /\b(error|exception|traceback|bug|fix)\b/i.test(normalized)) {
    if (/traceback/i.test(normalized) && /root cause/i.test(normalized) && /smallest|focused|minimal/i.test(normalized)) return finish(normalized, "Your debugging request already states the evidence and scope.");
    return finish("Inspect the Python error and traceback, identify the root cause, and implement the smallest focused fix without changing unrelated behavior.", "Makes the Python debugging goal and desired fix clear.");
  }

  if (/\b(explain|describe|understand|overview)\b.*\b(project|workspace|codebase|repository|repo)\b/i.test(normalized)) {
    if (/architect|main director|important files|key files|components interact/i.test(normalized)) return finish(normalized, "Your project explanation request is already specific.");
    return finish("Explain the project's architecture, main directories, important files, and how its major components interact.", "Adds the architecture and component details relevant to your project explanation.");
  }

  if (/\b(add|implement|enable|create)\b.*\bdark mode\b|\bdark mode\b/i.test(normalized)) {
    if (/light theme|light mode/i.test(normalized) && /toggle|switch/i.test(normalized) && /components|layout|ui/i.test(normalized)) return finish(normalized, "Your theme request already describes the expected behavior.");
    return finish("Add a dark and light theme toggle, preserve the current layout, and adapt the main UI components to the selected theme.", "Adds the theme toggle and the UI behavior that goes with it.");
  }

  if (/\b(database|sql)\b.*\b(query|queries|performance|optimi[sz])\b|\boptimi[sz]e\b.*\b(database|queries)\b/i.test(normalized)) {
    if (/bottleneck/i.test(normalized) && /preserv/i.test(normalized) && /efficient|alternative|index/i.test(normalized)) return finish(normalized, "Your database request already includes the performance goal and constraint.");
    return finish("Inspect the existing database queries, identify performance bottlenecks, and recommend or implement efficient alternatives while preserving their behavior.", "Focuses the database request on bottlenecks and behavior-preserving improvements.");
  }

  return finish(normalized, "Keeps your request intact and ready to send.");
}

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
    return <main className="app webview-error"><section role="alert"><h1>Mantis could not render this view</h1><p>{this.state.error.message || "An unexpected Webview rendering error occurred."}</p><div className="proposal-actions"><button className="primary-action" onClick={() => this.setState({ error: undefined })}>Retry</button><button onClick={() => window.location.reload()}>Reload Mantis</button></div></section></main>;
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
        change_type: change.change_type === "modify" ? "modify" : change.change_type === "delete" ? "delete" : "create",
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
function providerLabel(value: unknown): string {
  const provider = String(value ?? "agent").toLowerCase();
  if (provider === "agent") return "Agent";
  if (provider === "groq") return "Groq";
  if (provider === "anthropic") return "Anthropic";
  if (provider === "mock" || provider === "mockprovider") return "MockProvider";
  return provider || "Agent";
}
function modelLabel(provider: unknown, value: unknown): string {
  const model = String(value ?? "");
  return String(provider ?? "").toLowerCase() === "groq" ? model.replace(/^openai\//i, "") : model;
}

export function App(): JSX.Element {
  const [messages, setMessages] = useState<Message[]>([]); const [input, setInput] = useState(""); const [mode, setMode] = useState<Mode>("auto"); const modeRef = useRef<Mode>("auto"); modeRef.current = mode; const [model, setModel] = useState("auto");
  const [backend, setBackend] = useState<BackendState>({ state: "initializing", url: "", offlineTestMode: true }); const [workspace, setWorkspace] = useState("No workspace selected"); const [indexing, setIndexing] = useState<string>();
  const [busy, setBusy] = useState(false); const [error, setError] = useState<string>(); const [usageOpen, setUsageOpen] = useState(false); const [historyOpen, setHistoryOpen] = useState(false); const [settingsOpen, setSettingsOpen] = useState(false); const [modeOpen, setModeOpen] = useState(false); const [modelOpen, setModelOpen] = useState(false);
  const [usageSnapshot, setUsageSnapshot] = useState<UsageSnapshot>(); const [optimizationSnapshot, setOptimizationSnapshot] = useState<OptimizationSnapshot>(); const [localUsage, setLocalUsage] = useState<LocalUsage>(initialLocalUsage); const [models, setModels] = useState<ModelOption[]>([]); const [terminalDiagnostics, setTerminalDiagnostics] = useState<TerminalDiagnostics>(); const inputRef = useRef<HTMLTextAreaElement>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]); const [historyQuery, setHistoryQuery] = useState(""); const [activeConversationId, setActiveConversationId] = useState<string>();
  const [renamingConversationId, setRenamingConversationId] = useState<string>(); const [renameTitle, setRenameTitle] = useState("");
  const [attachment, setAttachment] = useState<Attachment>();
  const [pendingSend, setPendingSend] = useState(false);
  const [editorContext, setEditorContext] = useState<EditorContext>({});
  const [livePromptSuggestion, setLivePromptSuggestion] = useState<LivePromptSuggestion>();
  const [promptSuggestionDraft, setPromptSuggestionDraft] = useState("");
  const [editingPromptSuggestion, setEditingPromptSuggestion] = useState(false);
  const [optimizePending, setOptimizePending] = useState(false);
  const [optimizeError, setOptimizeError] = useState<string>();
  const optimizeRequestId = useRef(0);
  const composerInputRef = useRef(input);
  composerInputRef.current = input;
  const chatRef = useRef<HTMLElement>(null);
  const followLatest = useRef(true);

  useEffect(() => {
    const listener = (event: MessageEvent): void => {
      const message = event.data as Record<string, unknown>;
      switch (message.type) {
        case "backend": {
          const status = message.status as BackendState;
          setBackend(status);
          if (status.state === "connected") setError(undefined);
          break;
        }
        case "models": setModels((message.models as ModelOption[]) ?? []); break;
        case "workspace": { setWorkspace(message.selected ? String(message.name ?? message.path ?? "Workspace") : String(message.message ?? "No workspace selected")); const job = message.indexing as { job_status?: string } | undefined; setIndexing(message.selected && job?.job_status && !["completed", "partial", "cancelled", "failed"].includes(job.job_status) ? job.job_status.replaceAll("-", " ") : undefined); break; }
        case "user": setMessages((current) => [...current, { role: "user", content: String(message.content ?? "") }]); break;
        case "assistant": { const responseUsage = message.usage as Message["usage"]; const rawAttachment = message.terminalAttachment as { command?: unknown; exitCode?: unknown } | undefined; const terminalAttachment = rawAttachment && typeof rawAttachment.command === "string" ? { command: rawAttachment.command, ...(typeof rawAttachment.exitCode === "number" ? { exitCode: rawAttachment.exitCode } : {}) } : undefined; setMessages((current) => [...current, { role: "assistant", content: String(message.content ?? ""), model: message.model ? String(message.model) : undefined, provider: message.provider ? String(message.provider) : undefined, offline: Boolean(message.offline), responseSource: String(message.responseSource ?? "backend"), usage: responseUsage, latencyMs: Number(message.latencyMs ?? 0), terminalAttachment, systemMessage: Boolean(message.systemMessage), context: message.context as ContextManifest | undefined }]); if (responseUsage) setLocalUsage((current) => ({ input: current.input + Number(responseUsage.prompt_tokens ?? 0), output: current.output + Number(responseUsage.completion_tokens ?? 0), total: current.total + Number(responseUsage.total_tokens ?? 0), requests: current.requests + 1, latency: Number(message.latencyMs ?? 0) })); break; }
        case "terminalDiagnostics": setTerminalDiagnostics(message.diagnostics as TerminalDiagnostics); break;
        case "editorContext": setEditorContext(message.context as EditorContext); break;
        case "promptOptimizationResult": {
          if (message.requestId !== optimizeRequestId.current) break;
          setOptimizePending(false);
          const suggestion = message.suggestion as PromptSuggestion;
          if (suggestion.original_prompt.trim() !== composerInputRef.current.trim()) break;
          const suggestionMode = message.mode as Mode;
          if (!["auto", "ask", "plan", "edit", "agent"].includes(suggestionMode) || suggestionMode !== modeRef.current) break;
          const next = { original: suggestion.original_prompt, text: suggestion.suggested_prompt, reason: suggestion.understanding, mode: suggestionMode };
          setLivePromptSuggestion(next);
          setPromptSuggestionDraft(next.text);
          setOptimizeError(undefined);
          break;
        }
        case "promptOptimizationError": {
          if (message.requestId !== optimizeRequestId.current) break;
          setOptimizePending(false);
          setOptimizeError(String(message.message ?? "Prompt optimization failed."));
          break;
        }
        case "sendStarted": setPendingSend(false); setInput(""); setAttachment(undefined); setBusy(true); break;
        case "proposal": { const proposal = normalizeProposal(message.proposal); if (!proposal) { setError("Mantis received an invalid edit proposal. The conversation remains available."); setBusy(false); break; } setMessages((current) => { const existing = current.findIndex((item) => item.proposal?.task_id === proposal.task_id); const card = { role: "assistant" as const, content: "", proposal }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } let userIndex = -1; for (let index = current.length - 1; index >= 0; index -= 1) if (current[index].role === "user" && current[index].content === proposal.instruction) { userIndex = index; break; } const next = [...current]; let insertAt = userIndex >= 0 ? userIndex + 1 : next.length; if (userIndex >= 0) { for (let index = userIndex + 1; index < next.length && next[index].role !== "user"; index += 1) if (next[index].role === "assistant") { insertAt = index + 1; break; } } next.splice(insertAt, 0, card); return next; }); setBusy(false); break; }
        case "plan": { const plan = message.plan as AgentPlan; setMessages((current) => { const existing = current.findIndex((item) => item.plan?.plan_id === plan.plan_id); const card = { role: "assistant" as const, content: "", plan }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } let userIndex = -1; for (let index = current.length - 1; index >= 0; index -= 1) if (current[index].role === "user" && current[index].content === plan.original_request) { userIndex = index; break; } const next = [...current]; next.splice(userIndex >= 0 ? userIndex + 1 : next.length, 0, card); return next; }); setBusy(false); break; }
        case "execution": { const execution = message.execution as ExecutionRecord; setMessages((current) => { const existing = current.findIndex((item) => item.execution?.execution_id === execution.execution_id); const card = { role: "assistant" as const, content: "", execution }; if (existing >= 0) { const next = [...current]; next[existing] = { ...next[existing], ...card }; return next; } const planIndex = current.findIndex((item) => item.plan?.plan_id === execution.plan_id); const next = [...current]; next.splice(planIndex >= 0 ? planIndex + 1 : next.length, 0, card); return next; }); break; }
        case "proposalStatus": { setMessages((current) => current.map((item) => item.proposal?.task_id === message.taskId ? { ...item, content: "", proposal: { ...item.proposal, status: "undone" } } : item)); break; }
        case "usage": setUsageSnapshot(message.snapshot as UsageSnapshot); break;
        case "optimization": setOptimizationSnapshot(message.snapshot as OptimizationSnapshot); break;
        case "usageError": setError(String(message.message ?? "Usage data is unavailable.")); break;
        case "busy": setBusy(Boolean(message.value)); if (!message.value) setPendingSend(false); break;
        case "error": setError(String(message.message ?? "Mantis request failed.")); setBusy(false); setPendingSend(false); setOptimizePending(false); break;
        case "newChat": setActiveConversationId(undefined); setMessages([]); setError(undefined); setInput(""); setAttachment(undefined); setLivePromptSuggestion(undefined); setPendingSend(false); setBusy(false); setUsageOpen(false); setHistoryOpen(false); setSettingsOpen(false); setModeOpen(false); setModelOpen(false); setLocalUsage(initialLocalUsage); setOptimizationSnapshot(undefined); break;
        case "historyList": setConversations((message.conversations as ConversationSummary[]) ?? []); setHistoryOpen(true); break;
        case "activeConversation": setActiveConversationId(String(message.conversationId ?? "")); break;
        case "historyLoaded": { const conversation = message.conversation as { conversation_id?: string; messages?: Message[] }; followLatest.current = true; setActiveConversationId(conversation.conversation_id); setMessages(conversation.messages ?? []); setHistoryOpen(false); setUsageOpen(false); setSettingsOpen(false); setAttachment(undefined); setLivePromptSuggestion(undefined); setPendingSend(false); setBusy(false); break; }
        case "proposalsCleared": setMessages((current) => current.filter((item) => !item.proposal)); break;
        case "composerContext": { const value = String(message.value ?? ""); if (value) setInput((current) => current || `${value}\n`); if (message.mode === "edit") setMode("edit"); if (message.attachment) setAttachment(message.attachment as Attachment); inputRef.current?.focus(); break; }
        case "attachmentRemoved": setAttachment(undefined); break;
      }
    };
    window.addEventListener("message", listener); vscode.postMessage({ type: "ready" }); return () => window.removeEventListener("message", listener);
  }, []);

  useEffect(() => {
    const original = input.trim();
    setLivePromptSuggestion(undefined);
    setEditingPromptSuggestion(false);
    if (!original) return;
    const timer = window.setTimeout(() => {
      const suggestion = buildLivePromptSuggestion(original, mode);
      setLivePromptSuggestion(suggestion);
      if (suggestion) {
        setPromptSuggestionDraft(suggestion.text);
        setOptimizeError(undefined);
      }
    }, 450);
    return () => window.clearTimeout(timer);
  }, [input, mode]);

  useEffect(() => {
    if (livePromptSuggestion && (livePromptSuggestion.original.trim() !== input.trim() || livePromptSuggestion.mode !== mode)) {
      setLivePromptSuggestion(undefined);
      setEditingPromptSuggestion(false);
    }
  }, [input, mode, livePromptSuggestion]);

  useEffect(() => { if (followLatest.current && chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight; }, [messages, busy, error]);
  useEffect(() => { if (settingsOpen) { setUsageOpen(false); setHistoryOpen(false); } }, [settingsOpen]);
  useEffect(() => { if (historyOpen) { setUsageOpen(false); setSettingsOpen(false); } }, [historyOpen]);

  const statusLabel = useMemo(() => { if (backend.offlineTestMode && ["connected", "waiting"].includes(backend.state)) return "Offline"; if (backend.state === "connected") return "Connected"; if (backend.state === "waiting") return "Waiting"; if (backend.state === "authentication-failed") return "Auth failed"; return backend.state.replaceAll("-", " "); }, [backend]);
  const effectiveProvider = backend.offlineTestMode || backend.provider === "mock" ? "MockProvider" : (backend.provider ?? "Claude"); const workspaceLabel = workspace.split(/[\\/]/).pop() || workspace; const selectedModel = models.find((item) => item.name === model || item.alias === model); const modeLabel = mode === "auto" ? "Auto" : mode === "ask" ? "Ask" : mode === "plan" ? "Plan" : mode === "edit" ? "Edit" : "Agent";
  // The host performs the handshake itself. Keep the composer usable while
  // that handshake is in flight instead of silently dropping the request.
  const canAttemptSend = ["initializing", "starting", "waiting", "connecting", "authenticating", "registering-workspace", "connected", "degraded", "recovering", "reconnecting"].includes(backend.state);
  const send = (): void => { const text = input.trim(); if (!text || busy || !canAttemptSend) return; if (pendingSend) return; setError(undefined); setOptimizeError(undefined); setPendingSend(true); setModeOpen(false); setModelOpen(false); vscode.postMessage({ type: "send", text, mode, model }); };
  const optimizePrompt = (): void => {
    const text = input.trim();
    if (!text || optimizePending) return;
    const requestId = ++optimizeRequestId.current;
    setOptimizePending(true);
    setOptimizeError(undefined);
    vscode.postMessage({ type: "optimizePrompt", requestId, text, mode, model, activeLanguage: attachment?.language ?? editorContext.language, activeFile: attachment?.path ?? editorContext.path, selection: attachment?.selection });
  };
  const usePromptSuggestion = (): void => {
    const accepted = promptSuggestionDraft.trim();
    if (!accepted) return;
    setInput(accepted);
    setLivePromptSuggestion(undefined);
    setEditingPromptSuggestion(false);
    setOptimizeError(undefined);
    inputRef.current?.focus();
  };
  const dismissPromptSuggestion = (): void => {
    setLivePromptSuggestion(undefined);
    setEditingPromptSuggestion(false);
  };
  const keyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>): void => { if (event.key === "Escape" && (busy || pendingSend)) { event.preventDefault(); event.stopPropagation(); vscode.postMessage({ type: "cancelRequest" }); return; } if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) { event.preventDefault(); event.stopPropagation(); send(); } };
  const refreshUsage = (): void => { setUsageOpen(true); setSettingsOpen(false); setHistoryOpen(false); vscode.postMessage({ type: "usage" }); }; const session = usageSnapshot?.session_usage; const month = usageSnapshot?.month_usage; const sessionTokens = backend.offlineTestMode ? localUsage.total : numberOf(session, "total_tokens"); const budgetLimit = Number(usageSnapshot?.limits_usd?.total ?? 0); const budgetUsed = Number(usageSnapshot?.total_cost_usd ?? 0); const budgetPercent = budgetLimit > 0 ? Math.min(100, Math.round((budgetUsed / budgetLimit) * 100)) : 0;
  const modeItems = [{ value: "auto", label: "Auto", description: "Choose Ask, Edit, or Agent automatically" }, { value: "ask", label: "Ask", description: "Understand and explain" }, { value: "plan", label: "Plan", description: "Create a plan" }, { value: "edit", label: "Edit - approval required", description: "Review before files change" }, { value: "agent", label: "Agent", description: "Plan, inspect, and request approval" }];

  return <WebviewErrorBoundary><main className="app">
    <header className="header"><div className="brand"><span className="brand-mark"><MantisMark size={22} /></span><strong>Mantis</strong></div><div className="header-actions"><button className="icon-button" title="New chat" aria-label="New chat" onClick={() => vscode.postMessage({ type: "newChat" })}><Icon name="plus" /></button><button className={`icon-button ${historyOpen ? "active" : ""}`} title="Conversation history" aria-label="Conversation history" onClick={() => { setHistoryOpen((value) => !value); setSettingsOpen(false); vscode.postMessage({ type: "history" }); }}><Icon name="history" /></button><button className={`icon-button ${usageOpen ? "active" : ""}`} title="Usage and cost" aria-label="Usage and cost" onClick={refreshUsage}><Icon name="usage" /></button><button className={`icon-button ${settingsOpen ? "active" : ""}`} title="Settings" aria-label="Settings" onClick={() => setSettingsOpen((value) => !value)}><Icon name="settings" /></button></div></header>
    <section className="status-strip" aria-label="Mantis status"><span className={`status-dot ${backend.state === "connected" ? "online" : ""}`} /><span className="status-primary">{statusLabel}</span><span className="status-divider">•</span><span className="workspace-name" title={workspace}>{workspaceLabel}</span>{indexing && <span className="status-indexing">{indexing}…</span>}<span className={`provider-label ${backend.offlineTestMode || backend.provider === "mock" ? "simulated-mode" : "live-mode"}`} role="status" aria-label={backend.offlineTestMode || backend.provider === "mock" ? "Offline simulation. Responses use MockProvider and are not billable." : `Live provider: ${providerLabel(effectiveProvider)}`} title={backend.offlineTestMode || backend.provider === "mock" ? "Offline simulation. MockProvider responses are simulated and non-billable." : `Configured provider: ${providerLabel(effectiveProvider)}`}>{backend.offlineTestMode || backend.provider === "mock" ? "MockProvider · simulated" : providerLabel(effectiveProvider)}</span>{backend.state !== "connected" && !busy && <button className="status-action" onClick={() => vscode.postMessage({ type: "retryConnection" })}>Retry</button>}</section>
    {backend.state !== "connected" && backend.message && <div className="backend-notice" role="status">{backend.message}</div>}{pendingSend && !busy && <div className="prompt-coach-loading" role="status">Preparing Context Preview…</div>}{terminalDiagnostics && <div className="capture-diagnostic" role="status" title={terminalDiagnostics.lastFilterReason}>Terminal capture: build {terminalDiagnostics.build ?? "unknown"} · {terminalDiagnostics.startEvents ?? 0} start / {terminalDiagnostics.endEvents ?? 0} end · fallback {terminalDiagnostics.fallbackCaptured ?? 0}/{terminalDiagnostics.fallbackAttempts ?? 0} · listeners {terminalDiagnostics.listenerRegistration ?? "unknown"} · terminal {terminalDiagnostics.lastReadTerminal ?? terminalDiagnostics.activeTerminalName ?? "none"} · {terminalDiagnostics.payload_output ? "payload attached" : "nothing read"}</div>}
    {usageOpen && <UsagePanel snapshot={usageSnapshot} offline={backend.offlineTestMode || backend.provider === "mock"} onClose={() => { setUsageOpen(false); vscode.postMessage({ type: "usageClosed" }); }} />}
    {settingsOpen && <section className="popover settings-panel" role="dialog" aria-label="Mantis settings"><div className="panel-heading"><strong>Settings</strong><button className="icon-button" aria-label="Close settings" onClick={() => setSettingsOpen(false)}><Icon name="close" /></button></div><div className="settings-row"><span>Provider</span><strong>{providerLabel(effectiveProvider)}</strong></div><div className="settings-row"><span>Backend</span><strong>{statusLabel}</strong></div><div className="settings-row"><span>Mode</span><strong>{backend.offlineTestMode ? "Offline testing" : "Configured"}</strong></div><div className="panel-actions"><button onClick={() => vscode.postMessage({ type: "openSettings" })}>Open VS Code settings</button><button onClick={() => vscode.postMessage({ type: "showDiagnostics" })}>Show diagnostics</button></div></section>}
    {historyOpen && <aside className="history-drawer" aria-label="Conversation history">
      <div className="history-heading"><strong>History</strong><button className="icon-button" aria-label="Close history" onClick={() => setHistoryOpen(false)}><Icon name="close" /></button></div>
      <button className="history-new" onClick={() => { setActiveConversationId(undefined); setHistoryOpen(false); vscode.postMessage({ type: "newChat" }); }}><Icon name="plus" /> New chat</button>
      <input className="history-search" value={historyQuery} onChange={(event) => setHistoryQuery(event.target.value)} placeholder="Search chats" aria-label="Search chats" />
      <div className="history-list">
        {conversations.filter((conversation) => conversation.title.toLowerCase().includes(historyQuery.trim().toLowerCase())).sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map((conversation) => <div className={`history-item ${activeConversationId === conversation.conversation_id ? "active" : ""}`} key={conversation.conversation_id}>
          <button className="history-open" onClick={() => vscode.postMessage({ type: "openConversation", conversationId: conversation.conversation_id })}><strong>{conversation.title || "Untitled chat"}</strong><small>{new Date(conversation.updated_at).toLocaleString()}</small></button>
          {renamingConversationId === conversation.conversation_id ? <div className="history-rename"><input value={renameTitle} onChange={(event) => setRenameTitle(event.target.value)} aria-label="Conversation title" onKeyDown={(event) => { if (event.key === "Enter" && renameTitle.trim()) { vscode.postMessage({ type: "renameConversation", conversationId: conversation.conversation_id, title: renameTitle.trim() }); setRenamingConversationId(undefined); setRenameTitle(""); } if (event.key === "Escape") { setRenamingConversationId(undefined); setRenameTitle(""); } }} autoFocus /><button onClick={() => { if (renameTitle.trim()) { vscode.postMessage({ type: "renameConversation", conversationId: conversation.conversation_id, title: renameTitle.trim() }); setRenamingConversationId(undefined); setRenameTitle(""); } }}>Save</button><button onClick={() => { setRenamingConversationId(undefined); setRenameTitle(""); }}>Cancel</button></div> : <div className="history-actions"><button title="Rename chat" aria-label={`Rename ${conversation.title}`} onClick={() => { setRenamingConversationId(conversation.conversation_id); setRenameTitle(conversation.title); }}>Rename</button><button title="Delete chat" aria-label={`Delete ${conversation.title}`} onClick={() => vscode.postMessage({ type: "deleteConversation", conversationId: conversation.conversation_id })}>Delete</button></div>}
        </div>)}
        {!conversations.length && <p className="history-empty">No conversations in this workspace.</p>}
        {conversations.length > 0 && !conversations.some((conversation) => conversation.title.toLowerCase().includes(historyQuery.trim().toLowerCase())) && <p className="history-empty">No matching chats.</p>}
      </div>
    </aside>}
    <section ref={chatRef} className="chat" aria-live="polite" onScroll={(event) => { const element = event.currentTarget; followLatest.current = element.scrollHeight - element.scrollTop - element.clientHeight < 64; }}>
      {messages.length === 0 && <div className="welcome"><div className="welcome-mark"><MantisMark size={42} /></div><h1>What shall we build?</h1><p>Ask questions, explore your code or plan a change.</p><div className="suggestions"><button onClick={() => setInput("Explain this project simply.")}>Explain this project</button><button onClick={() => setInput("Review the current file.")}>Review current file</button><button onClick={() => setInput("Find potential bugs.")}>Find potential bugs</button><button onClick={() => setInput("Plan a new feature.")}>Plan a feature</button></div>{!workspace.startsWith("No workspace") && backend.state === "connected" ? <span className="welcome-hint">{workspaceLabel} is ready</span> : <button className="open-workspace" onClick={() => vscode.postMessage({ type: "selectWorkspace" })}>Open a workspace</button>}</div>}
      {messages.map((message, index) => <article className={`message ${message.role}`} key={`${index}-${message.content.slice(0, 12)}`}><div className="message-label">{message.role === "user" ? "You" : <><span className="message-mark"><MantisMark size={13} /></span> Mantis</>}</div>{!message.proposal && !message.plan && !message.execution && message.content && <div className="message-body"><Markdown content={message.content} /></div>}{message.proposal && <ProposalCard proposal={message.proposal} />}{message.plan && <AgentPlanCard plan={message.plan} />}{message.execution && <ExecutionCard execution={message.execution} />}{message.terminalAttachment && <div className="message-attachment">Terminal attached: <code>{message.terminalAttachment.command}</code>{message.terminalAttachment.exitCode !== undefined ? ` (exit code ${message.terminalAttachment.exitCode})` : ""}</div>}{message.role === "assistant" && message.systemMessage && <div className="message-meta">Mantis system message</div>}{message.role === "assistant" && !message.systemMessage && message.model && <div className="message-meta">{message.offline ? `Simulated ${tokens(message.usage?.total_tokens)} tokens · $0.00` : `${providerLabel(message.provider)}${String(message.provider).toLowerCase() === "agent" ? "" : ` · ${modelLabel(message.provider, message.model)}`} · ${tokens(message.usage?.total_tokens)}`}{message.latencyMs ? ` · ${Math.round(message.latencyMs)} ms` : ""}</div>}</article>)}
      {busy && <div className="typing" role="status"><span /><span /><span /> Mantis is thinking</div>}{error && <div className="error" role="alert">{error}<button className="text-button" onClick={() => setError(undefined)}>Dismiss</button></div>}
    </section>
    <footer className="composer-wrap">{livePromptSuggestion && <PromptSuggestionInline suggestion={livePromptSuggestion} draft={promptSuggestionDraft} editing={editingPromptSuggestion} optimizing={optimizePending} error={optimizeError} onDraftChange={setPromptSuggestionDraft} onUse={usePromptSuggestion} onEdit={() => { setPromptSuggestionDraft(livePromptSuggestion.text); setEditingPromptSuggestion(true); }} onDismiss={dismissPromptSuggestion} onKeepOriginal={dismissPromptSuggestion} />}{optimizeError && !livePromptSuggestion && <div className="prompt-optimize-error" role="alert">{optimizeError}</div>}{attachment && <div className="attachment-chip" title={attachment.selection ? `${attachment.path} · Lines ${(attachment.startLine ?? 0) + 1}–${(attachment.endLine ?? attachment.startLine ?? 0) + 1}` : attachment.path}><span>{attachment.path}{attachment.selection ? ` · Lines ${(attachment.startLine ?? 0) + 1}–${(attachment.endLine ?? attachment.startLine ?? 0) + 1}` : ""}</span><button aria-label="Remove code attachment" onClick={() => vscode.postMessage({ type: "removeAttachment" })}>×</button></div>}<div className="composer"><textarea ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={keyDown} placeholder={backend.state === "connected" ? "Ask Mantis anything…" : (backend.message ?? "Waiting for the backend…")} rows={2} aria-label="Ask Mantis anything" /><div className="composer-toolbar"><div className="composer-left"><button className="toolbar-button" title="Add the active selection" aria-label="Add selection" onClick={() => vscode.postMessage({ type: "addSelection" })}><Icon name="plus" /></button><Selector open={modeOpen} setOpen={setModeOpen} label={modeLabel} items={modeItems} onSelect={(value) => setMode(value as Mode)} /></div><div className="composer-right"><button className="toolbar-button prompt-optimize-button" title="Generate a model-powered suggestion for this prompt" aria-label="Suggest or optimize prompt" onClick={optimizePrompt} disabled={!input.trim() || optimizePending}>{optimizePending ? "Optimizing…" : "Optimize"}</button><Selector open={modelOpen} setOpen={setModelOpen} label={selectedModel?.display_name ?? (model === "auto" ? "Auto" : model === "haiku" ? "Claude Haiku" : model === "sonnet" ? "Claude Sonnet" : "Claude Opus")} items={(models.length ? models : [{ name: "auto", display_name: "Auto", purpose: "Automatic routing" }, { name: "haiku", display_name: "Claude Haiku", purpose: "Lightweight tasks" }, { name: "sonnet", display_name: "Claude Sonnet", purpose: "General development" }, { name: "opus", display_name: "Claude Opus", purpose: "Complex reasoning", approved: false }]).map((item) => ({ value: item.alias ?? item.name, label: item.display_name ?? item.name, description: item.purpose ?? "Model profile", disabled: item.name === "opus" && item.approved === false }))} onSelect={setModel} /><button className="toolbar-button usage-mini" title="Usage and cost" aria-label="Usage and cost" onClick={refreshUsage}><Icon name="usage" /></button><button className={`send-button ${busy ? "stop" : ""}`} onClick={busy ? () => vscode.postMessage({ type: "cancelRequest" }) : send} disabled={!busy && (!input.trim() || !canAttemptSend)} aria-label={busy ? "Stop" : "Send"}>{busy ? <Icon name="stop" /> : <Icon name="send" />}</button></div></div></div><div className="composer-meta"><span>{mode === "edit" ? "File changes require your approval" : mode === "agent" ? "Agent planning only · no files or commands will run" : `Mode: ${modeLabel}`}</span><span title="Context window usage is unavailable until the backend provides a verified estimate">Context —</span></div></footer>
  </main></WebviewErrorBoundary>;
}

export function PromptSuggestionInline({ suggestion, draft, editing, error, onDraftChange, onUse, onEdit, onDismiss, onKeepOriginal }: { suggestion: LivePromptSuggestion; draft: string; editing: boolean; optimizing?: boolean; error?: string; onDraftChange: (value: string) => void; onUse: () => void; onEdit: () => void; onDismiss: () => void; onKeepOriginal: () => void }): JSX.Element {
  return <section className="live-prompt-suggestion" aria-label="Prompt suggestion"><div className="live-prompt-heading"><strong>Prompt suggestion · {suggestion.mode} mode</strong><span>{suggestion.reason}</span></div><div className="live-prompt-original"><strong>Original prompt</strong><p>{suggestion.original}</p></div><div className="live-prompt-improved"><strong>Suggested prompt</strong>{editing ? <textarea className="live-prompt-editor" aria-label="Edit prompt suggestion" value={draft} onChange={(event) => onDraftChange(event.target.value)} rows={3} /> : <p className="live-prompt-text">{suggestion.text}</p>}</div><div className="live-prompt-actions"><button className="primary-action" onClick={onUse} disabled={!draft.trim()}>Use Suggestion</button>{!editing && <button onClick={onEdit}>Edit Suggestion</button>}{editing && <button onClick={onUse} disabled={!draft.trim()}>Use Edited Suggestion</button>}<button onClick={onDismiss}>Dismiss</button><button onClick={onKeepOriginal}>Keep Original</button></div>{error && <div className="prompt-optimize-error" role="alert">{error}</div>}</section>;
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

export function ProposalCard({ proposal: input }: { proposal: EditProposal }): JSX.Element {
  const proposal: EditProposal = {
    ...input,
    summary: String(input.summary ?? ""),
    changes: Array.isArray(input.changes) ? input.changes.map((change) => ({
      ...change,
      depends_on: Array.isArray(change.depends_on) ? change.depends_on : [],
      validation_errors: Array.isArray(change.validation_errors) ? change.validation_errors : [],
    })) : [],
  };
  const minus = "\u2212";
  const send = (action: string, path?: string): void => vscode.postMessage({ type: "editAction", action, taskId: proposal.task_id, proposalId: proposal.change_set_id, path });
  const pendingChanges = proposal.changes.filter((item) => item.status === "pending");
  const appliedChanges = proposal.changes.filter((item) => item.status === "applied");
  const rejectedChanges = proposal.changes.filter((item) => item.status === "rejected");
  const undoneChanges = proposal.changes.filter((item) => item.status === "undone");
  const total = (items: typeof proposal.changes): { additions: number; deletions: number } => items.reduce((sum, item) => ({ additions: sum.additions + item.additions, deletions: sum.deletions + item.deletions }), { additions: 0, deletions: 0 });
  const pending = pendingChanges.length > 0 && proposal.status !== "conflict";
  const byPath = new Map(proposal.changes.map((item) => [item.path, item]));
  const dependencyGuidance = pendingChanges.flatMap((item) => { const required = item.depends_on.filter((path) => byPath.get(path)?.status !== "applied"); if (!required.length) return []; const names = required.length > 1 ? `${required.slice(0, -1).join(", ")} and ${required[required.length - 1]}` : required[0]; return [`Accept ${names} before accepting ${item.path}.`]; });
  const failedRollback = proposal.status === "conflict" || proposal.summary.toLowerCase().includes("rollback") || proposal.summary.toLowerCase().includes("restore failed");
  const heading = failedRollback || proposal.status === "conflict" ? "Changes need review" : proposal.status === "rejected" ? "Changes rejected" : proposal.status === "undone" ? "Changes reverted" : undoneChanges.length > 0 ? "Some changes reverted" : appliedChanges.length > 0 && (pendingChanges.length > 0 || rejectedChanges.length > 0) ? "Some changes applied" : proposal.status === "applied" ? "Changes applied" : "Proposed changes";
  const appliedTotal = total(appliedChanges);
  const allTotal = total(proposal.changes);
  const summary = failedRollback ? proposal.summary : proposal.status === "undone" ? "Original files restored." : proposal.status === "rejected" && appliedChanges.length === 0 ? "No files were modified." : undoneChanges.length > 0 && pendingChanges.length > 0 ? `${undoneChanges.length} file${undoneChanges.length === 1 ? "" : "s"} reverted · ${pendingChanges.length} pending` : appliedChanges.length > 0 && pendingChanges.length > 0 ? `${appliedChanges.length} applied, ${pendingChanges.length} pending · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : appliedChanges.length > 0 && rejectedChanges.length > 0 ? `${appliedChanges.length} applied, ${rejectedChanges.length} rejected · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : appliedChanges.length > 0 ? `${appliedChanges.length} of ${proposal.changes.length} files applied · +${appliedTotal.additions} ${minus}${appliedTotal.deletions}` : `${proposal.changes.length} file${proposal.changes.length === 1 ? "" : "s"} · +${allTotal.additions} ${minus}${allTotal.deletions}`;
  const firstPending = pendingChanges[0];
  return <section className="proposal-card" aria-label="Proposed file changes">
    <strong className="proposal-heading">{heading}</strong><small className="proposal-summary">{summary}</small>
    {proposal.summary && pending && <p className="proposal-description">{proposal.summary}</p>}
    {proposal.changes.map((change) => <div className="proposal-file" key={change.path}>
      <div className="proposal-file-row"><span className={`proposal-operation ${change.change_type}`} aria-label={change.change_type === "create" ? "Added file" : change.change_type === "delete" ? "Deleted file" : "Modified file"}>{change.status === "applied" ? <Icon name="check" size={12} /> : change.change_type === "create" ? "A" : change.change_type === "delete" ? "D" : "M"}</span><button className="proposal-path" title={`Open diff for ${change.path}`} aria-label={`Open diff for ${change.path}`} onClick={() => send("preview", change.path)}>{change.path}</button><small className="proposal-line-count">+{change.additions} {minus}{change.deletions}</small>{proposal.status !== "conflict" && change.status === "pending" && change.validation_status === "valid" && <span className="proposal-row-actions"><button className="proposal-icon-action" title={`Accept ${change.path}`} aria-label={`Accept ${change.path}`} onClick={() => send("accept", change.path)}><Icon name="check" size={12} /></button><button className="proposal-icon-action reject" title={`Reject ${change.path}`} aria-label={`Reject ${change.path}`} onClick={() => send("reject", change.path)}><Icon name="close" size={12} /></button></span>}</div>
      {change.depends_on.length > 0 && <small className="proposal-dependencies">Requires {change.depends_on.join(", ")}</small>}
      {change.status !== "pending" && <small className={`proposal-state ${change.status}`}>{change.status === "applied" ? "Applied" : change.status === "undone" ? "Reverted" : change.status === "rejected" ? "Rejected" : change.status === "conflict" ? "Conflict - review required" : change.status}</small>}
      {proposal.status === "conflict" && change.status === "pending" && <small className="proposal-state conflict">Blocked until recovery is reviewed</small>}
      {change.validation_errors.length > 0 && <small className="proposal-error">{change.validation_errors.join("; ")}</small>}
    </div>)}
    {dependencyGuidance.length > 0 && pending && <p className="proposal-guidance" role="status">{dependencyGuidance.join(" ")} Use Accept All to approve the complete proposal.</p>}
    {failedRollback && <p className="proposal-error" role="alert">Some files may need manual recovery. Review the error details before continuing.</p>}
    {pending && <div className="proposal-actions">{firstPending && <button onClick={() => send("preview", firstPending.path)}>Review</button>}<button className="primary-action" onClick={() => send("acceptAll")}>Accept All</button><button onClick={() => send("rejectAll")}>Reject All</button><button className="subtle-action" onClick={() => send("cancel")}>Cancel</button></div>}
    {appliedChanges.length > 0 && proposal.status !== "conflict" && <div className="proposal-actions"><button onClick={() => send("undo")}>Undo</button></div>}
    {rejectedChanges.length > 0 && appliedChanges.length > 0 && <small className="proposal-state">{rejectedChanges.length} file{rejectedChanges.length === 1 ? "" : "s"} rejected; applied files are listed above.</small>}
  </section>;
}

function Selector({ open, setOpen, label, items, onSelect }: { open: boolean; setOpen: (value: boolean) => void; label: string; items: Array<{ value: string; label: string; description: string; disabled?: boolean }>; onSelect: (value: string) => void }): JSX.Element { return <div className="selector-wrap"><button className="selector-button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>{label}<Icon name="chevron" size={13} /></button>{open && <div className="selector-menu" role="menu">{items.map((item) => <button key={item.value} role="menuitem" disabled={item.disabled} onClick={() => { onSelect(item.value); setOpen(false); }}><span>{item.label}</span><small>{item.description}</small></button>)}</div>}</div>; }

function UsagePanel({ snapshot, offline, onClose }: { snapshot?: UsageSnapshot; optimization?: OptimizationSnapshot; localUsage: LocalUsage; sessionTokens: number; budgetPercent: number; offline: boolean; onClose: () => void }): JSX.Element {
  const provider = String(snapshot?.active_provider ?? "unknown").toLowerCase();
  const providerStatus = snapshot?.provider_status?.[provider];
  const rateLimits = providerStatus?.rate_limits ?? {};
  const value = (key: string): string => rateLimits[key] ? tokens(rateLimits[key]) : "Unavailable";
  const reset = (key: string): string => rateLimits[key] ? String(rateLimits[key]) : "Unavailable";
  const isGroq = provider === "groq";
  const hasLimits = Object.keys(rateLimits).length > 0;
  return <section className="usage-panel" role="dialog" aria-label="Provider limits dashboard">
    <div className="panel-heading"><div><strong>API limits</strong><small>{provider === "unknown" ? "Connected provider" : provider === "anthropic" ? "Claude API" : provider === "groq" ? "Groq API" : `${provider} API`}</small></div><button className="icon-button" aria-label="Close usage" onClick={onClose}><Icon name="close" /></button></div>
    <div className="usage-notice">{offline ? "Offline mode: no provider quota is being consumed." : "Latest provider-reported remaining limits"}</div>
    <section className="usage-section"><h2>{isGroq ? "Groq remaining limits" : "Claude remaining limits"}</h2>
      {!hasLimits && <p className="empty-note">No limit headers captured yet. Send one live request; {isGroq ? "Groq" : "Claude"} returns the current remaining quota with its response.</p>}
      {hasLimits && <>
        <div className="metric-grid">
          {isGroq ? <>
            <Metric label="Requests remaining (RPD)" value={value("x-ratelimit-remaining-requests")} />
            <Metric label="Requests limit (RPD)" value={value("x-ratelimit-limit-requests")} />
            <Metric label="Tokens remaining (TPM)" value={value("x-ratelimit-remaining-tokens")} />
            <Metric label="Tokens limit (TPM)" value={value("x-ratelimit-limit-tokens")} />
          </> : <>
            <Metric label="Requests remaining" value={value("anthropic-ratelimit-requests-remaining")} />
            <Metric label="Requests limit" value={value("anthropic-ratelimit-requests-limit")} />
            <Metric label="Input tokens remaining" value={value("anthropic-ratelimit-input-tokens-remaining")} />
            <Metric label="Output tokens remaining" value={value("anthropic-ratelimit-output-tokens-remaining")} />
          </>}
        </div>
        <div className="budget-line muted"><span>Requests reset</span><span>{reset(isGroq ? "x-ratelimit-reset-requests" : "anthropic-ratelimit-requests-reset")}</span></div>
        <div className="budget-line muted"><span>{isGroq ? "Tokens reset" : "Input tokens reset"}</span><span>{reset(isGroq ? "x-ratelimit-reset-tokens" : "anthropic-ratelimit-input-tokens-reset")}</span></div>
        {!isGroq && <div className="budget-line muted"><span>Output tokens reset</span><span>{reset("anthropic-ratelimit-output-tokens-reset")}</span></div>}
      </>}
      <small className="metric-source">{providerStatus?.model_id ? `Model: ${providerStatus.model_id} · ` : ""}{providerStatus?.updated_at ? `Updated: ${new Date(providerStatus.updated_at).toLocaleString()}` : "Waiting for the first provider response"}. Dollar balance is not exposed by a normal API key.</small>
    </section>
  </section>;
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }): JSX.Element { return <div className="metric"><small>{label}</small><strong>{value}</strong>{detail && <span>{detail}</span>}</div>; }
