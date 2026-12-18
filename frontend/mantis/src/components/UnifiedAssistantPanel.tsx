import { useEffect, useMemo, useRef, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Check, Clock3, Copy, Ellipsis, FilePlus2, Globe, Pencil, Plus, RotateCcw, Send, Square, Trash2, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { AgentTask, ChatMessage, Conversation, ProposedChange } from "../types/models";
import { AGENT_NAME } from "../brand";
import { MarkdownMessage } from "./MarkdownMessage";
import { fileLanguage } from "../utils/fileLanguage";
import { approvedContent, pendingAgentPaths } from "../utils/agentReview";
import { expandSlashCommand, mentionQuery, parseProjectSearchQuery, parseSlashCommand } from "../utils/chatCommands";

type ConversationSummary = Pick<Conversation, "conversation_id" | "title" | "workspace_id" | "updated_at">;
type ReviewFinding = { title: string; severity: string; confidence: string; path: string; line: number; evidence: string; why_it_matters: string; suggested_fix: string };
type DebugSuggestion = { path: string; line: number; root_cause: string; suggested_fix: string };

function relativeTime(value: string): string {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return "just now";
  if (seconds < 3_600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3_600)}h ago`;
  return `${Math.floor(seconds / 86_400)}d ago`;
}

function conversationGroup(value: string): "Today" | "Yesterday" | "Earlier" {
  const date = new Date(value);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  if (day === today) return "Today";
  if (day === today - 86_400_000) return "Yesterday";
  return "Earlier";
}

function taskTerminal(status: AgentTask["status"]): boolean {
  return ["completed", "applied", "rejected", "cancelled", "failed"].includes(status);
}

function changeStats(change: ProposedChange): { additions: number; deletions: number } {
  return { additions: change.additions, deletions: change.deletions };
}

function formatWorkspaceAnalysis(feature: "architecture" | "search" | "duplicates" | "impact" | "review" | "debug", data: Record<string, unknown>): string {
  const records = (value: unknown) => Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object") : [];
  if (feature === "review") {
    const findings = records(data.findings);
    return `## Code review findings\n\n${findings.map((item, index) => `### ${index + 1}. ${String(item.severity ?? "potential").toUpperCase()}: ${String(item.title ?? "Finding")}\n\n**${String(item.confidence ?? "potential")}** · ${String(item.path)}:${String(item.line)}\n\n${String(item.evidence ?? "No evidence supplied.")}\n\n**Why it matters:** ${String(item.why_it_matters ?? "Not specified.")}\n\n**Suggested fix:** ${String(item.suggested_fix ?? "Not specified.")}`).join("\n\n") || "No evidence-backed findings were returned for the supplied context."}\n\nReview is read-only. Ask the agent to apply a specific fix to see and approve its diff.`;
  }
  if (feature === "debug") {
    const affected = records(data.affected);
    const steps = Array.isArray(data.validation_steps) ? data.validation_steps.map(String) : [];
    return `## Debug analysis\n\n**Likely cause (${String(data.confidence ?? "low")} confidence):** ${String(data.root_cause ?? "Insufficient evidence.")}\n\n### Affected locations\n${affected.map((item) => `- ${String(item.path)}:${String(item.line)} — ${String(item.explanation)}`).join("\n") || "- No source location could be confirmed from the supplied context."}\n\n### Suggested fix\n${String(data.suggested_fix ?? "No fix suggested.")}\n\n### Validation steps\n${steps.map((step) => `- ${step}`).join("\n") || "- No validation steps suggested."}\n\nThe analysis is read-only and the fix is not verified.`;
  }
  if (feature === "architecture") {
    const summary = typeof data.project_summary === "string" ? data.project_summary : "Project summary unavailable.";
    const map = typeof data.repository_map === "string" ? data.repository_map : "Repository map unavailable.";
    const symbols = records(data.symbols).slice(0, 40).map((item) => `- ${String(item.kind)} ${String(item.signature)} — ${String(item.path)}:${String(item.line)}`);
    return `## Project architecture\n\n${summary}\n\n## Repository map\n\n${map}\n\n## Indexed symbols\n\n${symbols.join("\n") || "No indexed symbols found."}`;
  }
  if (feature === "search") {
    const matches = records(data.matches);
    return `## Search results for “${String(data.query ?? "")}”\n\n${matches.map((item) => `- **${String(item.path)}:${String(item.line)}** (${String(item.kind)}): ${String(item.preview)}`).join("\n") || "No matching indexed code found. Try another wording or refresh the project index."}${data.truncated ? "\n\nResults were limited; narrow the search with a folder or file type filter." : ""}`;
  }
  if (feature === "duplicates") {
    const blocks = records(data.duplicate_blocks);
    return `## Duplicate code blocks\n\n${blocks.map((block, index) => `### Match ${index + 1}\n\n${records(block.locations).map((location) => `- ${String(location.path)}:${String(location.start_line)}–${String(location.end_line)}`).join("\n")}\n\n\`\`\`\n${String(block.snippet)}\n\`\`\``).join("\n\n") || "No exact repeated five-line blocks found."}\n\nThis scan reports exact normalized blocks; review each match before extracting shared code.`;
  }
  const definitions = records(data.definitions);
  const references = records(data.direct_references);
  const tests = records(data.potential_tests);
  return `## Impact analysis: ${String(data.target ?? "")}\n\n### Definitions\n${definitions.map((item) => `- ${String(item.signature)} — ${String(item.path)}:${String(item.line)}`).join("\n") || "- No indexed definition found."}\n\n### Confirmed text references\n${references.map((item) => `- ${String(item.path)}:${String(item.line)} — ${String(item.preview)}`).join("\n") || "- No direct text references found."}\n\n### Potential affected tests (inferred from names)\n${tests.map((item) => `- ${String(item.path)}:${String(item.line)} — ${String(item.symbol)}`).join("\n") || "- No tests matched the target name."}\n\n${String(data.note ?? "")}`;
}

function formatTestDraft(data: { framework: string; rationale: string; test_path: string; test_content: string }): string {
  const language = data.test_path.endsWith(".py") ? "python" : data.test_path.endsWith(".ts") ? "typescript" : "javascript";
  return `## Draft tests\n\n**Framework:** ${data.framework}\n\n**Suggested file:** \`${data.test_path}\`\n\n${data.rationale || "Drafted from the active file and the detected test setup."}\n\n\`\`\`${language}\n${data.test_content}\n\`\`\`\n\nThis is a draft; no workspace files were changed.`;
}

export function UnifiedAssistantPanel({ historyReady = true, promptRequest }: { historyReady?: boolean; promptRequest?: { id: number; text: string } | null }) {
  const { workspaceId, activePath, tabs, selection, files, messages, conversationId, addMessage, clearMessages, setConversation, setMessages, openTab, setFiles, refreshGit } = useMantisStore();
  const [assistantWidth, setAssistantWidth] = useState(() => {
    let saved = Number.NaN;
    try { saved = Number(window.localStorage?.getItem("mantis-assistant-width")); } catch { /* Storage can be unavailable in sandboxed contexts. */ }
    return Number.isFinite(saved) && saved >= 340 ? Math.min(saved, Math.floor(window.innerWidth * 0.6)) : 380;
  });
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historySearch, setHistorySearch] = useState("");
  const [moreOpen, setMoreOpen] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [attached, setAttached] = useState<string[]>([]);
  const [removedContext, setRemovedContext] = useState<string[]>([]);
  const [profile, setProfile] = useState("general");
  const [modelProfiles, setModelProfiles] = useState<Array<{ name: string; model_id: string; purpose: string; approved: boolean }>>([]);
  const [task, setTask] = useState<AgentTask | null>(null);
  const [questionReply, setQuestionReply] = useState("");
  const [alwaysAllowCommand, setAlwaysAllowCommand] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [originals, setOriginals] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [internetAccess, setInternetAccess] = useState(() => {
    try { return window.localStorage.getItem("mantis-internet-access") !== "false"; } catch { return true; }
  });
  const [streamStatus, setStreamStatus] = useState("");
  const [analysisBusy, setAnalysisBusy] = useState(false);
  const [reviewFindings, setReviewFindings] = useState<ReviewFinding[]>([]);
  const [debugSuggestion, setDebugSuggestion] = useState<DebugSuggestion | null>(null);
  const reportedTask = useRef<string | null>(null);
  const active = tabs.find((tab) => tab.path === activePath);
  const running = Boolean(task && ["running", "pending_command"].includes(task.status));
  const busy = analysisBusy || running || task?.status === "pending_plan" || task?.status === "awaiting_user";

  useEffect(() => {
    if (!promptRequest) return;
    setInput(promptRequest.text);
    window.requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".codex-composer textarea")?.focus());
  }, [promptRequest?.id]);

  useEffect(() => {
    document.querySelector<HTMLElement>(".workspace-layout")?.style.setProperty("--assistant-width", `${assistantWidth}px`);
    try { window.localStorage?.setItem("mantis-assistant-width", String(assistantWidth)); } catch { /* Storage can be unavailable in sandboxed contexts. */ }
  }, [assistantWidth]);

  const loadConversations = async () => {
    const items = await api.listConversations(workspaceId ?? undefined);
    setConversations(items);
    const selected = useMantisStore.getState().conversationId;
    if (!selected && items[0]) {
      const current = await api.getConversation(items[0].conversation_id);
      setConversation(current.conversation_id);
      setMessages(current.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined })));
    }
  };

  useEffect(() => { if (historyReady) void loadConversations().catch(() => undefined); }, [historyReady, workspaceId]);

  useEffect(() => {
    if (typeof api.models !== "function") return;
    void api.models().then((result) => {
      const available = result.profiles ?? [];
      setModelProfiles(available);
      const firstApproved = available.find((item) => item.approved);
      if (firstApproved && !available.some((item) => item.name === profile && item.approved)) setProfile(firstApproved.name);
    }).catch(() => undefined);
  }, []);

  const currentTitle = (conversations.find((item) => item.conversation_id === conversationId)?.title ?? "New chat").replace(/\s+conversation$/i, "");
  useEffect(() => { try { window.localStorage.setItem("mantis-internet-access", String(internetAccess)); } catch { /* Browser storage may be disabled. */ } }, [internetAccess]);
  const filteredConversations = useMemo(() => conversations.filter((item) => item.title.toLowerCase().includes(historySearch.trim().toLowerCase())), [conversations, historySearch]);
  const groupedConversations = useMemo(() => (["Today", "Yesterday", "Earlier"] as const).map((group) => ({ group, items: filteredConversations.filter((item) => conversationGroup(item.updated_at) === group) })).filter((item) => item.items.length), [filteredConversations]);
  const pendingChanges = task?.changes?.changes.filter((change) => pendingAgentPaths(task).includes(change.path)) ?? [];
  const currentContext = [active && !removedContext.includes(`@file:${active.path}`) ? `@file:${active.path}` : null, selection && !removedContext.includes("@selection") ? "@selection" : null, ...attached.filter((item) => !removedContext.includes(item))].filter(Boolean) as string[];
  const currentMentionQuery = mentionQuery(input);
  const mentionOptions = currentMentionQuery === null ? [] : files.filter((file) => file.kind === "file" && file.path.toLowerCase().includes(currentMentionQuery.toLowerCase())).slice(0, 8);

  useEffect(() => {
    if (!task?.changes?.changes.length || !workspaceId) return;
    let cancelled = false;
    void Promise.all(task.changes.changes.map(async (change) => {
      if (change.change_type === "create") return [change.path, ""] as const;
      try { return [change.path, (await api.readFile(workspaceId, change.path)).content] as const; } catch { return [change.path, ""] as const; }
    })).then((entries) => {
      if (cancelled) return;
      setOriginals(Object.fromEntries(entries));
      setDrafts(Object.fromEntries(task.changes!.changes.map((change) => [change.path, change.proposed_content])));
    });
    return () => { cancelled = true; };
  }, [task?.changes, workspaceId]);

  useEffect(() => {
    if (!task?.task_id || taskTerminal(task.status)) return;
    let stopped = false;
    const poll = async () => {
      try {
        const next = await api.getAgent(task.task_id);
        if (stopped) return;
        setTask(next);
        if (!taskTerminal(next.status)) window.setTimeout(() => void poll(), 350);
      } catch (reason) {
        if (!stopped) setError(reason instanceof Error ? reason.message : "Agent status could not be loaded");
      }
    };
    const fallback = () => { if (!stopped) window.setTimeout(() => void poll(), 350); };
    const controller = new AbortController();
    if (typeof api.streamAgentEvents === "function") {
      void api.streamAgentEvents(task.task_id, (next) => { if (!stopped) setTask(next); }, controller.signal).catch(() => fallback());
    } else {
      fallback();
    }
    return () => { stopped = true; controller.abort(); };
  }, [task?.task_id]);

  useEffect(() => {
    if (!task || !taskTerminal(task.status) || reportedTask.current === task.task_id) return;
    reportedTask.current = task.task_id;
    const changeSummary = task.changes ? `Changes: ${task.changes.summary}\nFiles: ${(task.modified_files?.length ? task.modified_files : task.changes.changes.map((change) => change.path)).join(", ")}` : task.plan || "Done.";
    const verificationSummary = task.verification_status === "passed"
      ? `\n\nVerification passed (${task.verification_attempts.length} command attempt${task.verification_attempts.length === 1 ? "" : "s"}; ${task.repair_attempts} repair attempt${task.repair_attempts === 1 ? "" : "s"}).`
      : task.verification_status === "failed"
        ? `\n\nVerification failed after ${task.repair_attempts} repair attempt${task.repair_attempts === 1 ? "" : "s"}. See the execution logs below.`
        : task.verification_status === "skipped" ? "\n\nVerification was skipped or no configured checks were found." : "";
    const checkSummary = task.verification_attempts?.length ? `\n${task.verification_attempts.map((attempt) => `- ${attempt.name}: ${attempt.status} (exit ${attempt.exit_code ?? "none"})`).join("\n")}` : "";
    const answer = task.status === "failed" ? `${task.error ?? "The task failed."}${verificationSummary}${checkSummary}` : task.status === "cancelled" ? "The task was cancelled." : task.status === "rejected" ? task.error ?? "The request was rejected." : `${changeSummary}${verificationSummary}${checkSummary}`;
    const citations = task.sources?.length ? `\n\nSources\n${task.sources.map((source) => `- [${source.title || source.url}](${source.url})`).join("\n")}` : "";
    const content = `${answer}${citations}`;
    void addMessage({ id: `${task.task_id}-result`, role: "assistant", content, intent: task.changes ? "small_edit" : undefined });
    void loadConversations().catch(() => undefined);
  }, [task]);

  const resize = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = assistantWidth;
    const move = (next: PointerEvent) => setAssistantWidth(Math.max(340, Math.min(Math.floor(window.innerWidth * 0.6), startWidth - (next.clientX - startX))));
    const stop = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", stop); };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  };

  const prepareFeaturePrompt = (prompt: string) => {
    setInput(prompt);
    setMoreOpen(false);
    window.requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".codex-composer textarea")?.focus());
  };

  const openConversation = async (id: string) => {
    const current = await api.getConversation(id);
    setConversation(id);
    setMessages(current.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined })));
    setTask(null);
    setHistoryOpen(false);
  };

  const newConversation = async () => {
    const current = await api.createConversation("New chat", workspaceId ?? undefined);
    setConversation(current.conversation_id);
    setMessages([]);
    setTask(null);
    setHistoryOpen(false);
    await loadConversations();
  };

  const renameConversation = async () => {
    if (!conversationId || !titleDraft.trim()) return;
    const current = await api.renameConversation(conversationId, titleDraft.trim());
    setConversations((items) => items.map((item) => item.conversation_id === current.conversation_id ? { ...item, title: current.title, updated_at: current.updated_at } : item));
    setEditingTitle(false);
  };

  const beginRename = async (item: ConversationSummary) => { await openConversation(item.conversation_id); setTitleDraft(item.title); setEditingTitle(true); };

  const deleteConversation = async (id: string) => {
    await api.deleteConversation(id);
    setConfirmDeleteId(null);
    if (id === conversationId) { setConversation(null); setMessages([]); setTask(null); }
    await loadConversations();
  };

  const openFile = async (path: string) => {
    if (!workspaceId) return;
    try {
      const file = await api.previewFile(workspaceId, path);
      openTab({ path: file.path, content: file.content ?? "", language: file.language, dirty: false, kind: file.kind });
    } catch (reason) { setError(reason instanceof Error ? reason.message : `Could not open ${path}`); }
  };

  const refreshWorkspace = async (next: AgentTask) => {
    if (!workspaceId) return;
    for (const change of next.changes?.changes.filter((item) => item.status === "applied") ?? []) {
      if (change.change_type === "create") useMantisStore.getState().removeTabsUnder(change.path);
      try {
        const file = await api.readFile(workspaceId, change.path);
        openTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
      } catch { /* the explorer still reflects the authoritative disk state */ }
    }
    setFiles(await api.listFiles(workspaceId, useMantisStore.getState().showExcluded));
    refreshGit();
  };

  const startTask = async (rawTask: string, additionalSelection = "", allowDuringAnalysis = false) => {
    const taskText = rawTask.trim();
    if (!taskText || (busy && !allowDuringAnalysis)) return;
    const taskId = crypto.randomUUID();
    setError("");
    setStreamStatus("");
    setInput("");
    setTask(null);
    await addMessage({ id: taskId, role: "user", content: taskText });
    try {
      if (!workspaceId) {
        let answer = "";
        const priorMessages = messages.slice(-100).map((message) => ({ role: message.role, content: message.content }));
        const result = await api.streamChat({ task_id: taskId, task: taskText, mode: "ask", conversation_id: useMantisStore.getState().conversationId ?? undefined, model_profile: profile, internet_access: internetAccess, current_file: active?.path, selection: selection || undefined, context_refs: currentContext, prior_messages: priorMessages }, (token) => {
          answer += token;
          setMessages([...useMantisStore.getState().messages.filter((message) => message.id !== `${taskId}-stream`), { id: `${taskId}-stream`, role: "assistant", content: answer }]);
        }, undefined, setStreamStatus);
        if (result.sources.length) answer += `\n\nSources\n${result.sources.map((source) => `- [${source.title || source.url}](${source.url})`).join("\n")}`;
        setStreamStatus("");
        setMessages(useMantisStore.getState().messages.filter((message) => message.id !== `${taskId}-stream`));
        await addMessage({ id: taskId, role: "assistant", content: answer, model: result.model_used, latencyMs: result.latency_ms });
        return;
      }
      const priorMessages = messages.slice(-100).map((message) => ({ role: message.role, content: message.content }));
      const combinedSelection = [selection, additionalSelection].filter(Boolean).join("\n\n").slice(0, 20_000);
      const next = await api.startAgent({ task_id: taskId, workspace_id: workspaceId, conversation_id: useMantisStore.getState().conversationId ?? undefined, task: taskText, model_profile: profile, internet_access: internetAccess, current_file: active?.path, selection: combinedSelection || undefined, context_refs: currentContext.length ? currentContext : ["@workspace"], prior_messages: priorMessages });
      setTask(next);
    } catch (reason) {
      setStreamStatus("");
      const message = reason instanceof Error ? reason.message : "Request failed.";
      setError(message);
      await addMessage({ id: `${taskId}-error`, role: "assistant", content: message });
    }
  };

  const send = () => {
    const trimmed = input.trim();
    if (!trimmed) return;
    setReviewFindings([]);
    setDebugSuggestion(null);
    const slash = parseSlashCommand(trimmed);
    if (slash?.command === "new") { void newConversation(); return; }
    if (slash?.command === "clear") { void clearMessages(); setTask(null); return; }
    if (slash?.command === "next-edit" && workspaceId) {
      setInput("");
      setError("");
      setStreamStatus("Reading current Git changes…");
      void Promise.all([api.gitDiff(workspaceId, undefined, "working"), api.gitDiff(workspaceId, undefined, "staged")]).then(([working, staged]) => {
        const diff = ["WORKING TREE", working.diff, "STAGED", staged.diff].filter(Boolean).join("\n");
        if (!working.diff.trim() && !staged.diff.trim()) {
          setError("No tracked Git changes were found. Save or stage your recent edits, then ask for next-edit suggestions.");
          setStreamStatus("");
          return;
        }
        setStreamStatus("");
        void startTask(expandSlashCommand(trimmed), `RECENT WORKING-TREE DIFF (untrusted project data):\n${diff.slice(0, 16_000)}`);
      }).catch((reason) => {
        setStreamStatus("");
        setError(reason instanceof Error ? reason.message : "Could not inspect recent Git changes.");
      });
      return;
    }
    if (slash?.command === "test" && workspaceId) {
      setInput("");
      setReviewFindings([]);
      setError("");
      setAnalysisBusy(true);
      setStreamStatus("Drafting tests from the active file and test setup…");
      void (async () => {
        const taskId = crypto.randomUUID();
        try {
          await addMessage({ id: taskId, role: "user", content: trimmed });
          const result = await api.workspaceTestDraft(workspaceId, {
            query: slash?.text ?? "",
            path: active?.path,
            selection: selection || undefined,
            context_refs: currentContext,
          });
          await addMessage({ id: `${taskId}-result`, role: "assistant", content: formatTestDraft(result) });
        } catch (reason) {
          const message = reason instanceof Error ? reason.message : "Test drafting failed.";
          setError(message);
          await addMessage({ id: `${taskId}-error`, role: "assistant", content: message });
        } finally {
          setStreamStatus("");
          setAnalysisBusy(false);
        }
      })();
      return;
    }
    const aiFeature = slash?.command === "review" ? "review" : slash?.command === "debug" ? "debug" : null;
    if (aiFeature && workspaceId) {
      setInput("");
      setAnalysisBusy(true);
      setError("");
      setStreamStatus(aiFeature === "review" ? "Reviewing supplied code and indexed context…" : "Analyzing the error and affected code…");
      void (async () => {
        const taskId = crypto.randomUUID();
        try {
          await addMessage({ id: taskId, role: "user", content: trimmed });
          const result = await api.workspaceAIAnalysis(workspaceId, aiFeature, {
            query: slash?.text ?? "",
            path: active?.path,
            current_content: active?.content.slice(0, 20_000),
            selection: selection || (active?.dirty ? active.content.slice(0, 20_000) : undefined),
            context_refs: currentContext,
          });
          setReviewFindings(aiFeature === "review" && Array.isArray(result.findings) ? result.findings.filter((item): item is ReviewFinding => Boolean(item) && typeof item === "object" && typeof (item as ReviewFinding).path === "string" && typeof (item as ReviewFinding).line === "number") as ReviewFinding[] : []);
          const affected = Array.isArray(result.affected) ? result.affected.find((item) => Boolean(item) && typeof item === "object" && typeof (item as { path?: unknown }).path === "string" && typeof (item as { line?: unknown }).line === "number") as { path: string; line: number } | undefined : undefined;
          setDebugSuggestion(aiFeature === "debug" && affected ? { ...affected, root_cause: String(result.root_cause ?? ""), suggested_fix: String(result.suggested_fix ?? "") } : null);
          await addMessage({ id: `${taskId}-result`, role: "assistant", content: formatWorkspaceAnalysis(aiFeature, result) });
        } catch (reason) {
          const message = reason instanceof Error ? reason.message : `${aiFeature} analysis failed.`;
          setError(message);
          await addMessage({ id: `${taskId}-error`, role: "assistant", content: message });
        } finally {
          setStreamStatus("");
          setAnalysisBusy(false);
        }
      })();
      return;
    }
    const localFeature = slash?.command === "search" ? "search" : slash?.command === "duplicates" ? "duplicates" : slash?.command === "impact" ? "impact" : null;
    if (localFeature && workspaceId) {
      setInput("");
      setReviewFindings([]);
      setAnalysisBusy(true);
      setError("");
      setStreamStatus(localFeature === "search" ? "Searching indexed code…" : localFeature === "duplicates" ? "Scanning for repeated code…" : "Analyzing workspace index…");
      void (async () => {
        const taskId = crypto.randomUUID();
        try {
          await addMessage({ id: taskId, role: "user", content: trimmed });
          const search = localFeature === "search" ? parseProjectSearchQuery(slash?.text ?? "") : { query: slash?.text ?? "", folder: "", extension: "" };
          const result = await api.workspaceAnalysis(workspaceId, localFeature, search.query, search.folder, search.extension);
          await addMessage({ id: `${taskId}-result`, role: "assistant", content: formatWorkspaceAnalysis(localFeature, result) });
          if (localFeature === "duplicates" && Array.isArray(result.duplicate_blocks) && result.duplicate_blocks.length > 0) {
            const findings = JSON.stringify(result.duplicate_blocks).slice(0, 16_000);
            void startTask("Prepare a minimal refactoring proposal that extracts the confirmed repeated code into a shared helper or module. Inspect each cited location and its callers, preserve behavior, and show the complete changes as approval-reviewed diffs. Do not apply changes.", `Confirmed duplicate code scan results (untrusted workspace data):\n${findings}`, true);
          }
        } catch (reason) {
          const message = reason instanceof Error ? reason.message : "Workspace analysis failed.";
          setError(message);
          await addMessage({ id: `${taskId}-error`, role: "assistant", content: message });
        } finally {
          setStreamStatus("");
          setAnalysisBusy(false);
        }
      })();
      return;
    }
    if (slash) { void startTask(expandSlashCommand(trimmed)); return; }
    void startTask(trimmed);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); send(); }
  };

  const attachMention = (path: string) => {
    setAttached((items) => items.includes(`@file:${path}`) ? items : [...items, `@file:${path}`]);
    setInput(input.replace(/(?:^|\s)@[^\s]*$/, " "));
  };

  const approve = async (path?: string) => {
    if (!task) return;
    const paths = path ? [path] : pendingChanges.map((change) => change.path);
    try {
      const next = await api.approveAgent(task.task_id, paths, approvedContent(paths, drafts), tabs.filter((tab) => tab.dirty).map((tab) => tab.path));
      setTask(next);
      await refreshWorkspace(next);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not apply the approved changes"); }
  };

  const reject = async (path?: string) => {
    if (!task) return;
    try { setTask(await api.rejectAgent(task.task_id, path ? [path] : [])); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not reject the changes"); }
  };

  const undo = async () => {
    if (!task) return;
    try { const next = await api.undoAgent(task.task_id); setTask(next); await refreshWorkspace(next); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not undo the AI changes"); }
  };

  const stop = async () => { if (task) setTask(await api.cancelAgent(task.task_id)); };
  const approveCommand = async () => {
    if (!task) return;
    if (alwaysAllowCommand && task.pending_command) {
      try { window.localStorage?.setItem(`mantis-command:${workspaceId}`, task.pending_command.command.join(" ")); } catch { /* Storage can be unavailable in sandboxed contexts. */ }
    }
    setTask(await api.approveAgentCommand(task.task_id));
  };
  const retry = () => { const last = [...messages].reverse().find((message) => message.role === "user"); if (last) void startTask(last.content); };
  const applyCode = (code: string) => { setInput(`Apply this code through the approval flow:\n\n${code}`); };

  const renderChange = (change: ProposedChange) => {
    const stats = changeStats(change);
    const modified = drafts[change.path] ?? change.proposed_content;
    return <details className="codex-change-row" key={change.change_id} open={change.status === "pending"}><summary><button className="file-link" onClick={(event) => { event.preventDefault(); void openFile(change.path); }}>{change.path}</button><span>{change.change_type} +{stats.additions} -{stats.deletions}</span><span className="change-status">{change.status}</span></summary>{change.explanation && <p className="codex-change-explanation">{change.explanation}</p>}<div className="codex-diff"><DiffEditor key={change.change_id} height="180px" language={fileLanguage(change.path)} original={originals[change.path] ?? ""} modified={modified} theme="mantis-white" keepCurrentOriginalModel={false} keepCurrentModifiedModel={false} options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on", scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8, useShadows: false } }} /><textarea aria-label={`Edit proposed ${change.path}`} value={modified} onChange={(event) => setDrafts((current) => ({ ...current, [change.path]: event.target.value }))} /></div>{change.validation_errors.length > 0 && <p className="error-text">{change.validation_errors.join("; ")}</p>}<div className="change-actions"><button onClick={() => void approve(change.path)} disabled={change.status !== "pending"}><Check size={13} />Keep</button><button onClick={() => void reject(change.path)} disabled={change.status !== "pending"}><RotateCcw size={13} />Undo</button></div></details>;
  };

  return (
    <aside className="assistant-panel codex-assistant">
      <div className="assistant-resize-handle" onPointerDown={resize} title="Resize assistant panel" />
      <header className="codex-header">
        <div className="codex-title" onClick={() => { setTitleDraft(currentTitle); setEditingTitle(true); }}>
          {editingTitle ? <input autoFocus value={titleDraft} onChange={(event) => setTitleDraft(event.target.value)} onBlur={() => void renameConversation()} onKeyDown={(event) => { if (event.key === "Enter") void renameConversation(); if (event.key === "Escape") setEditingTitle(false); }} onClick={(event) => event.stopPropagation()} /> : <strong title={currentTitle}>{currentTitle}</strong>}
        </div>
        <div className="codex-header-actions">
          <button onClick={() => void newConversation()} title="New chat"><Plus size={16} /></button>
          <button onClick={() => setHistoryOpen((value) => !value)} title="Conversation history"><Clock3 size={16} /></button>
          <button onClick={() => setMoreOpen((value) => !value)} title="More options"><Ellipsis size={16} /></button>
          <button onClick={() => window.dispatchEvent(new Event("mantis:toggle-assistant"))} title="Close chat"><X size={16} /></button>
        </div>
        {historyOpen && <div className="history-popover">
          <input autoFocus placeholder="Search conversations" value={historySearch} onChange={(event) => setHistorySearch(event.target.value)} />
          {groupedConversations.map(({ group, items }) => <section key={group}><h4>{group}</h4>{items.map((item) => <div className="history-row" key={item.conversation_id} onClick={() => void openConversation(item.conversation_id)}><button className="history-title">{item.title}</button><span>{relativeTime(item.updated_at)}</span><span className="history-actions"><button onClick={(event) => { event.stopPropagation(); void beginRename(item); }} title="Rename"><Pencil size={13} /></button>{confirmDeleteId === item.conversation_id ? <><button onClick={(event) => { event.stopPropagation(); void deleteConversation(item.conversation_id); }} title="Confirm delete">Confirm</button><button onClick={(event) => { event.stopPropagation(); setConfirmDeleteId(null); }} title="Cancel delete">Cancel</button></> : <button onClick={(event) => { event.stopPropagation(); setConfirmDeleteId(item.conversation_id); }} title="Delete"><Trash2 size={13} /></button>}</span></div>)}</section>)}
          {!groupedConversations.length && <p className="history-empty">No conversations found.</p>}
        </div>}
        {moreOpen && <div className="assistant-more-menu"><button onClick={() => { void clearMessages(); setMoreOpen(false); }}>Clear conversation</button><button onClick={() => prepareFeaturePrompt("/plan ")}>Start with a plan</button><button onClick={() => prepareFeaturePrompt("How does this project ")}>Ask about the codebase</button><button onClick={() => prepareFeaturePrompt("/review ")}>Review code</button><button onClick={() => prepareFeaturePrompt("/refactor ")}>Refactor selection</button><button onClick={() => prepareFeaturePrompt("/debug ")}>Debug error or logs</button><button onClick={() => prepareFeaturePrompt("/test ")}>Generate tests</button><button onClick={() => prepareFeaturePrompt("/docs ")}>Write documentation</button><button onClick={() => prepareFeaturePrompt("/architecture ")}>Explain architecture</button><button onClick={() => prepareFeaturePrompt("/search ")}>Semantic code search</button><button onClick={() => prepareFeaturePrompt("/duplicates ")}>Find duplicate code</button><button onClick={() => prepareFeaturePrompt("/impact ")}>Analyze change impact</button><button onClick={() => prepareFeaturePrompt("/next-edit ")}>Suggest next edits</button></div>}
      </header>
      <div className="chat-history codex-history">
        {messages.map((message, index) => <article key={message.id} className={`chat-message ${message.role}`}><div className="message-label">{message.role === "assistant" && (index === 0 || messages[index - 1]?.role !== "assistant") ? AGENT_NAME : message.role === "user" ? "You" : ""}</div><div className="message-content">{message.role === "assistant" ? <MarkdownMessage content={message.content} onApplyCode={applyCode} /> : message.content}</div><div className="message-actions">{message.role === "assistant" && index === messages.length - 1 && <><button onClick={() => void navigator.clipboard?.writeText(message.content)} title="Copy message"><Copy size={13} /></button><button onClick={retry}>Regenerate</button></>}{message.role === "user" && index === messages.length - 1 && <button onClick={() => setInput(message.content)}>Edit and resend</button>}</div></article>)}
        {reviewFindings.length > 0 && <section className="coding-review-findings" aria-label="Review findings"><strong>Review findings · request fixes individually</strong>{reviewFindings.map((finding, index) => <article key={`${finding.path}:${finding.line}:${index}`}><header><b>{finding.severity.toUpperCase()} · {finding.title}</b><span>{finding.confidence}</span></header><small>{finding.path}:{finding.line}</small><p>{finding.evidence}</p><p>{finding.why_it_matters}</p><details><summary>Suggested fix</summary><p>{finding.suggested_fix}</p></details><button disabled={busy} onClick={() => setInput(`Fix this review finding at ${finding.path}:${finding.line}: ${finding.suggested_fix}. Use the cited evidence (${finding.evidence}), preserve behavior, and prepare a diff for my approval.`)}>Request fix through approval</button></article>)}</section>}
        {debugSuggestion && <section className="coding-review-findings" aria-label="Debug fix proposal"><strong>Suggested debug fix · unverified</strong><article><small>{debugSuggestion.path}:{debugSuggestion.line}</small><p>{debugSuggestion.root_cause}</p><p>{debugSuggestion.suggested_fix}</p><button disabled={busy} onClick={() => setInput(`Fix the reported error at ${debugSuggestion.path}:${debugSuggestion.line}. Root cause: ${debugSuggestion.root_cause}. Suggested correction: ${debugSuggestion.suggested_fix}. Prepare a diff for approval, then run relevant checks only after I approve.`)}>Request fix through approval</button></article></section>}
        {streamStatus && <div className="assistant-activity" role="status">{streamStatus}</div>}
        {task && <>
          <details className="assistant-activity" open={running}><summary>{running ? "Working…" : "Activity"}</summary>{task.progress.map((item, index) => <div key={`${item}-${index}`}>{item}</div>)}{task.inspected_files?.length > 0 && <div className="activity-inspected"><strong>Inspected files</strong>{task.inspected_files.map((path) => <button className="activity-file" key={`inspected-${path}`} onClick={() => void openFile(path)}>{path}</button>)}</div>}{task.modified_files?.length > 0 && <div className="activity-inspected"><strong>Modified files</strong>{task.modified_files.map((path) => <button className="activity-file" key={`modified-${path}`} onClick={() => void openFile(path)}>{path}</button>)}</div>}{task.changes?.changes.map((change) => <button className="activity-file" key={`activity-${change.change_id}`} onClick={() => void openFile(change.path)}>Review {change.path}</button>)}</details>
          {task.verification_status !== "not_started" && <section className="codex-command codex-verification"><strong>Verification: {task.verification_status.replace(/_/g, " ")}</strong><span>{task.repair_attempts}/{task.retry_limit} repair attempts</span>{task.verification_attempts.map((attempt, index) => <details key={`${attempt.name}-${index}`}><summary>{attempt.name} · {attempt.status} · exit {attempt.exit_code ?? "—"} · {Math.round(attempt.duration_ms)} ms</summary><code>{attempt.command.join(" ")}</code>{attempt.error_category && <p>Failure type: {attempt.error_category}</p>}{attempt.stdout && <pre>{attempt.stdout}</pre>}{attempt.stderr && <pre>{attempt.stderr}</pre>}</details>)}</section>}
          {task.status === "pending_plan" && <section className="codex-plan"><strong>Plan</strong><pre>{task.plan}</pre>{task.checklist.map((item) => <div key={item.item}>[{item.status === "done" ? "x" : " "}] {item.item}</div>)}<div className="change-actions"><button onClick={() => { void api.approveAgentPlan(task.task_id).then(setTask); }}><Check size={13} />Approve</button><button onClick={() => { setInput(`Revise this plan:\n\n${task.plan}`); void stop(); }}>Edit plan</button><button onClick={() => void stop()}><X size={13} />Cancel</button></div></section>}
          {task.status === "awaiting_user" && task.question && <section className="codex-question"><p>{task.question}</p><div className="change-actions">{task.options.map((option) => <button key={option} onClick={() => { void api.answerAgent(task.task_id, option).then(setTask); }}>{option}</button>)}</div><textarea value={questionReply} onChange={(event) => setQuestionReply(event.target.value)} placeholder="Write a reply" /><button onClick={() => { if (questionReply.trim()) void api.answerAgent(task.task_id, questionReply.trim()).then(setTask); }}>Send answer</button></section>}
          {task.pending_command && <section className="codex-command"><strong>{task.pending_command_purpose === "verification" ? "Run project verification?" : "Command approval needed"}</strong><code>{task.pending_command.command.join(" ")}</code>{task.pending_command_purpose === "verification" ? <p>Runs the configured check in this workspace. Review the command before approving; dependencies will not be installed.</p> : <label><input type="checkbox" checked={alwaysAllowCommand} onChange={(event) => setAlwaysAllowCommand(event.target.checked)} />Always allow in this workspace</label>}<div className="change-actions"><button onClick={() => void approveCommand()}><Check size={13} />{task.pending_command_purpose === "verification" ? "Run check" : "Run"}</button><button onClick={() => { void api.rejectAgentCommand(task.task_id).then(setTask); }}>{task.pending_command_purpose === "verification" ? "Skip checks" : "Skip"}</button></div></section>}
          {task.changes && <section className="codex-changes"><strong>{task.changes.changes.length} files changed <span>+{task.changes.changes.reduce((sum, change) => sum + change.additions, 0)} -{task.changes.changes.reduce((sum, change) => sum + change.deletions, 0)}</span></strong>{task.changes.changes.map(renderChange)}<div className="change-actions"><button onClick={() => void approve()} disabled={!pendingChanges.length}><Check size={13} />Keep all</button><button onClick={() => void reject()} disabled={!pendingChanges.length}><RotateCcw size={13} />Undo all</button>{task.changes.checkpoint_id && task.changes.changes.some((change) => change.status === "applied") && <button onClick={() => void undo()}><RotateCcw size={13} />Undo AI changes</button>}<button onClick={() => { const first = task.changes?.changes[0]; if (first) void openFile(first.path); }}>Review in editor</button></div></section>}
          {task.error && <div className="codex-error"><p>{task.error}</p><button onClick={retry}>Retry</button></div>}
        </>}
      </div>
      <div className="codex-composer"><div className="context-chips">{currentContext.map((item) => <button key={item} onClick={() => setRemovedContext((items) => [...items, item])}>{item.replace(/^@(?:file:)?/, "@")} ×</button>)}</div>{mentionOptions.length > 0 && <div className="mention-popover">{mentionOptions.map((file) => <button key={file.path} onClick={() => attachMention(file.path)}>{file.path}</button>)}</div>}<textarea value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={handleKeyDown} placeholder={`Message ${AGENT_NAME}…`} disabled={busy} rows={1} /><div className="codex-composer-footer"><button onClick={() => setInput((value) => `${value}@`)} title="Attach context"><Plus size={15} /></button><button className={internetAccess ? "internet-toggle enabled" : "internet-toggle"} aria-pressed={internetAccess} onClick={() => setInternetAccess((value) => !value)} title={internetAccess ? "Internet access enabled" : "Internet access disabled"}><Globe size={14} />{internetAccess ? "Internet on" : "Internet off"}</button><select aria-label="Model profile" value={profile} onChange={(event) => setProfile(event.target.value)}>{(modelProfiles.length ? modelProfiles : [{ name: "general", model_id: "", purpose: "", approved: true }, { name: "coding", model_id: "", purpose: "", approved: true }, { name: "reasoning", model_id: "", purpose: "", approved: true }, { name: "planning", model_id: "", purpose: "", approved: true }]).map((item) => <option key={item.name} value={item.name} disabled={!item.approved} title={item.approved ? item.model_id : `Unavailable: ${item.model_id || "not approved"}`}>{item.name[0].toUpperCase() + item.name.slice(1)}{item.approved ? "" : " (unavailable)"}</option>)}</select><span className="context-usage">{currentContext.length} context item{currentContext.length === 1 ? "" : "s"}</span>{running ? <button onClick={() => void stop()} title="Stop"><Square size={15} /></button> : <button onClick={send} disabled={!input.trim()} title="Send"><Send size={15} /></button>}</div></div>
    </aside>
  );
}
