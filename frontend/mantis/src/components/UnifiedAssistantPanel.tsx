import { useEffect, useMemo, useRef, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Check, Clock3, Copy, Ellipsis, FilePlus2, ImagePlus, Pencil, Plus, RotateCcw, Send, Square, Trash2, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { AgentTask, ChatMessage, Conversation, ImageAttachment, MemoryState, ProposedChange } from "../types/models";
import { AGENT_NAME } from "../brand";
import { MarkdownMessage } from "./MarkdownMessage";
import { fileLanguage } from "../utils/fileLanguage";
import { approvedContent, pendingAgentPaths } from "../utils/agentReview";
import { expandSlashCommand, mentionQuery, parseSlashCommand } from "../utils/chatCommands";

type ConversationSummary = Pick<Conversation, "conversation_id" | "title" | "workspace_id" | "updated_at">;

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
  return ["completed", "applied", "rejected", "cancelled", "failed", "paused"].includes(status);
}

function taskStatusLabel(status: AgentTask["status"]): string {
  return ({ queued: "Queued", running: "Working", waiting_for_provider: "Waiting for provider", waiting_for_user: "Waiting for your answer", waiting_for_approval: "Needs your approval", pending_plan: "Plan approval needed", awaiting_user: "Waiting for your answer", pending_command: "Needs command approval", pending_approval: "Needs your approval", paused: "Paused", completed: "Completed", applied: "Completed", rejected: "Rejected", cancelled: "Cancelled", failed: "Failed" } as Record<AgentTask["status"], string>)[status];
}

function changeStats(change: ProposedChange): { additions: number; deletions: number } {
  return { additions: change.additions, deletions: change.deletions };
}

const ACCEPTED_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_IMAGE_SIZE = 5 * 1024 * 1024;
const MAX_IMAGE_ATTACHMENTS = 4;

export function UnifiedAssistantPanel() {
  const { workspaceId, activePath, tabs, selection, files, messages, conversationId, addMessage, clearMessages, setConversation, setMessages, openTab, setFiles, refreshGit } = useMantisStore();
  const [assistantWidth, setAssistantWidth] = useState(() => {
    const saved = Number(localStorage.getItem("mantis-assistant-width"));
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
  const [imageAttachments, setImageAttachments] = useState<ImageAttachment[]>([]);
  const [attachmentError, setAttachmentError] = useState("");
  const [removedContext, setRemovedContext] = useState<string[]>([]);
  const [profile, setProfile] = useState("auto");
  const [modelProfiles, setModelProfiles] = useState<Array<{ name: string; alias?: string; model_id: string; display_name?: string; purpose: string; approved: boolean }>>([]);
  const [modelStatus, setModelStatus] = useState("Claude live calls disabled");
  const [task, setTask] = useState<AgentTask | null>(null);
  const [runHistory, setRunHistory] = useState<AgentTask[]>([]);
  const [questionReply, setQuestionReply] = useState("");
  const [allowedScope] = useState("");
  const [acceptanceCriteria] = useState("");
  const [alwaysAllowCommand, setAlwaysAllowCommand] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [originals, setOriginals] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [memory, setMemory] = useState<MemoryState | null>(null);
  const reportedTask = useRef<string | null>(null);
  const imageInput = useRef<HTMLInputElement>(null);
  const imageAttachmentsRef = useRef<ImageAttachment[]>([]);
  const active = tabs.find((tab) => tab.path === activePath);
  const running = Boolean(task && ["queued", "running", "waiting_for_provider"].includes(task.status));
  const busy = running || ["pending_command", "pending_plan", "awaiting_user"].includes(task?.status ?? "");

  useEffect(() => {
    document.querySelector<HTMLElement>(".workspace-layout")?.style.setProperty("--assistant-width", `${assistantWidth}px`);
    localStorage.setItem("mantis-assistant-width", String(assistantWidth));
  }, [assistantWidth]);

  const loadConversations = async () => {
    // Load the durable history index without a transient workspace-ID filter.
    // Workspace registrations are recreated after backend restarts, while the
    // conversation database is intentionally retained.
    const items = await api.listConversations();
    setConversations(items);
    const selected = useMantisStore.getState().conversationId;
    if (!selected && items[0]) {
      const current = await api.getConversation(items[0].conversation_id);
      setConversation(current.conversation_id);
      setMessages(current.messages.map((message) => ({ id: message.message_id, role: message.role, content: message.content, model: message.model ?? undefined, latencyMs: message.latency_ms ?? undefined })));
    }
  };

  const loadMemory = async () => {
    if (!workspaceId || typeof api.memory !== "function") {
      setMemory(null);
      return;
    }
    setMemory(await api.memory(workspaceId));
  };

  useEffect(() => { void loadConversations().catch(() => undefined); }, [workspaceId]);
  useEffect(() => { void loadMemory().catch((reason) => setError(reason instanceof Error ? reason.message : "Project memory could not be loaded")); }, [workspaceId]);

  useEffect(() => {
    if (typeof api.models !== "function") return;
    void api.models().then((result) => {
      const available = result.profiles ?? [];
      setModelProfiles([{ name: "auto", alias: "auto", model_id: "", display_name: "Auto (Sonnet default)", purpose: "Deterministic task-based routing", approved: true }, ...available]);
      setModelStatus(result.live_calls_enabled ? `Claude ${result.routing_mode ?? "auto"} routing enabled` : "Claude live calls disabled");
    }).catch(() => undefined);
  }, []);

  const currentTitle = (conversations.find((item) => item.conversation_id === conversationId)?.title ?? "New chat").replace(/\s+conversation$/i, "");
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
  }, [task?.task_id, task?.status]);

  useEffect(() => {
    if (!task || !taskTerminal(task.status) || reportedTask.current === task.task_id) return;
    reportedTask.current = task.task_id;
    const content = task.status === "failed" ? task.error ?? "The task failed." : task.status === "cancelled" ? "The task was cancelled." : task.status === "rejected" ? task.error ?? "The request was rejected." : task.changes ? `Changes are ready: ${task.changes.summary}` : task.plan || "Done.";
    void addMessage({ id: `${task.task_id}-result`, role: "assistant", content, intent: task.changes ? "small_edit" : undefined });
    void loadConversations().catch(() => undefined);
    void loadMemory().catch(() => undefined);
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

  const startTask = async (rawTask: string) => {
    const taskText = rawTask.trim();
    if (!taskText || busy) return;
    const taskId = crypto.randomUUID();
    setError("");
    setInput("");
    setTask(null);
    await addMessage({ id: taskId, role: "user", content: taskText });
    try {
      if (!workspaceId) {
        const result = await api.chat({ task_id: taskId, task: taskText, mode: "ask", model_profile: profile, workspace_id: workspaceId ?? undefined, conversation_id: useMantisStore.getState().conversationId ?? undefined, current_file: active?.path, current_content: active?.dirty ? active.content : undefined, selection: selection || undefined, context_refs: currentContext, prior_messages: messages.slice(-20).map((message) => ({ role: message.role, content: message.content })) });
        await addMessage({ id: result.task_id, role: "assistant", content: result.answer, model: result.model_used, latencyMs: result.latency_ms, contextFiles: result.context_files, intent: result.metadata?.intent as ChatMessage["intent"] });
        return;
      }
      const next = await api.startAgent({ task_id: taskId, workspace_id: workspaceId, task: taskText, conversation_id: useMantisStore.getState().conversationId ?? undefined, model_profile: profile, current_file: active?.path, current_content: active?.dirty ? active.content : undefined, selection: selection || undefined, context_refs: currentContext.length ? currentContext : ["@workspace"], prior_messages: messages.slice(-20).map((message) => ({ role: message.role, content: message.content })), intake: { allowed_scope: allowedScope.split(/[,\n]/).map((item) => item.trim()).filter(Boolean), acceptance_criteria: acceptanceCriteria.split(/\n/).map((item) => item.trim()).filter(Boolean) } });
      setTask(next);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Request failed.";
      setError(message);
      await addMessage({ id: `${taskId}-error`, role: "assistant", content: message });
    }
  };

  const send = () => {
    const trimmed = input.trim();
    if (!trimmed) return;
    const slash = parseSlashCommand(trimmed);
    if (slash?.command === "new") { void newConversation(); return; }
    if (slash?.command === "clear") { void clearMessages(); setTask(null); return; }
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

  const attachImages = (files: FileList | null) => {
    if (!files?.length) return;
    const selected = Array.from(files);
    const available = MAX_IMAGE_ATTACHMENTS - imageAttachments.length;
    if (available <= 0) {
      setAttachmentError(`You can attach up to ${MAX_IMAGE_ATTACHMENTS} screenshots.`);
      return;
    }
    const accepted = selected.slice(0, available);
    const rejected = selected.slice(available);
    const invalid = accepted.filter((file) => !ACCEPTED_IMAGE_TYPES.includes(file.type));
    const oversized = accepted.filter((file) => file.size > MAX_IMAGE_SIZE);
    const valid = accepted.filter((file) => ACCEPTED_IMAGE_TYPES.includes(file.type) && file.size <= MAX_IMAGE_SIZE);
    if (invalid.length || oversized.length || rejected.length) {
      setAttachmentError(
        invalid.length
          ? "Only PNG, JPEG, and WebP screenshots are supported."
          : oversized.length
            ? "Each screenshot must be 5 MB or smaller."
            : `You can attach up to ${MAX_IMAGE_ATTACHMENTS} screenshots.`,
      );
    } else {
      setAttachmentError("");
    }
    setImageAttachments((current) => [
      ...current,
      ...valid.map((file) => ({
        id: crypto.randomUUID(),
        name: file.name,
        mimeType: file.type,
        size: file.size,
        previewUrl: URL.createObjectURL(file),
      })),
    ]);
  };

  const removeImageAttachment = (id: string) => {
    setImageAttachments((current) => {
      const removed = current.find((attachment) => attachment.id === id);
      if (removed) URL.revokeObjectURL(removed.previewUrl);
      return current.filter((attachment) => attachment.id !== id);
    });
    setAttachmentError("");
  };

  imageAttachmentsRef.current = imageAttachments;
  useEffect(() => () => {
    imageAttachmentsRef.current.forEach((attachment) => URL.revokeObjectURL(attachment.previewUrl));
  }, []);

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
  const approveMemory = async (proposalId: string) => {
    if (!workspaceId) return;
    try {
      await api.approveMemory(workspaceId, proposalId);
      await loadMemory();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "The memory proposal could not be approved"); }
  };
  const rejectMemory = async (proposalId: string) => {
    if (!workspaceId) return;
    try {
      await api.rejectMemory(workspaceId, proposalId);
      await loadMemory();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "The memory proposal could not be rejected"); }
  };
  const forgetMemory = async (fact: string) => {
    if (!workspaceId) return;
    try {
      await api.proposeMemory(workspaceId, { action: "remove", fact, existing_fact: fact, reason: "Requested by the user from the project memory panel." });
      await loadMemory();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "The memory removal could not be proposed"); }
  };
  const approveCommand = async () => {
    if (!task) return;
    if (alwaysAllowCommand && task.pending_command) localStorage.setItem(`mantis-command:${workspaceId}`, task.pending_command.command.join(" "));
    setTask(await api.approveAgentCommand(task.task_id));
  };
  const retry = () => {
    if (task?.debug_stage === "diagnosed" && task.task_id) { void api.retryDebug(task.task_id).then(setTask).catch((reason) => setError(reason instanceof Error ? reason.message : "Debug retry could not start")); return; }
    const last = [...messages].reverse().find((message) => message.role === "user");
    if (last) void startTask(last.content);
  };
  const applyCode = (code: string) => { setInput(`Apply this code through the approval flow:\n\n${code}`); };

  const renderChange = (change: ProposedChange) => {
    const stats = changeStats(change);
    const modified = drafts[change.path] ?? change.proposed_content;
    return <details className="codex-change-row" key={change.change_id} open={change.status === "pending"}><summary><button className="file-link" onClick={(event) => { event.preventDefault(); void openFile(change.path); }}>{change.path}</button><span>{change.change_type} +{stats.additions} -{stats.deletions}</span><span className="change-status">{change.status}</span></summary><div className="codex-diff"><DiffEditor key={change.change_id} height="180px" language={fileLanguage(change.path)} original={originals[change.path] ?? ""} modified={modified} theme="mantis-white" keepCurrentOriginalModel={false} keepCurrentModifiedModel={false} options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on", scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8, useShadows: false } }} /><textarea aria-label={`Edit proposed ${change.path}`} value={modified} onChange={(event) => setDrafts((current) => ({ ...current, [change.path]: event.target.value }))} /></div>{change.validation_errors.length > 0 && <p className="error-text">{change.validation_errors.join("; ")}</p>}<div className="change-actions"><button onClick={() => void approve(change.path)} disabled={change.status !== "pending"}><Check size={13} />Keep</button><button onClick={() => void reject(change.path)} disabled={change.status !== "pending"}><RotateCcw size={13} />Undo</button></div></details>;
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
        {moreOpen && <div className="assistant-more-menu"><button onClick={() => { void clearMessages(); setMoreOpen(false); }}>Clear conversation</button><button onClick={() => { setInput("/plan "); setMoreOpen(false); }}>Start with a plan</button></div>}
      </header>
      <div className="chat-history codex-history">
        {memory && (memory.entries.length > 0 || memory.proposals.length > 0) && <details className="memory-panel">
          <summary>Project memory <span>{memory.proposals.length} pending</span></summary>
          {memory.proposals.map((proposal) => <section className="memory-proposal" key={proposal.proposal_id}>
            <strong>{proposal.action === "add" ? "Remember" : proposal.action === "update" ? "Update" : "Forget"}</strong>
            <p>{proposal.fact}</p>
            {proposal.existing_fact && <small>Replaces: {proposal.existing_fact}</small>}
            <small>{proposal.reason}</small>
            <div className="change-actions"><button onClick={() => void approveMemory(proposal.proposal_id)}><Check size={13} />Approve</button><button onClick={() => void rejectMemory(proposal.proposal_id)}><X size={13} />Reject</button></div>
          </section>)}
          {memory.entries.length > 0 && <section className="memory-entries"><strong>Current facts</strong>{memory.entries.map((fact) => <div key={fact}><span>{fact}</span><button onClick={() => void forgetMemory(fact)} title={`Forget ${fact}`}>Forget</button></div>)}</section>}
        </details>}
        {messages.map((message, index) => <article key={message.id} className={`chat-message ${message.role}`}><div className="message-label">{message.role === "assistant" && (index === 0 || messages[index - 1]?.role !== "assistant") ? AGENT_NAME : message.role === "user" ? "You" : ""}</div><div className="message-content">{message.role === "assistant" ? <MarkdownMessage content={message.content} onApplyCode={applyCode} /> : message.content}</div><div className="message-actions">{message.role === "assistant" && index === messages.length - 1 && <><button onClick={() => void navigator.clipboard?.writeText(message.content)} title="Copy message"><Copy size={13} /></button><button onClick={retry}>Regenerate</button></>}{message.role === "user" && index === messages.length - 1 && <button onClick={() => setInput(message.content)}>Edit and resend</button>}</div></article>)}
        {task && <>
          <details className="assistant-activity" open={running}><summary>{running ? "Working…" : "Activity"}</summary>{task.progress.map((item, index) => <div key={`${item}-${index}`}>{item}</div>)}{task.changes?.changes.map((change) => <button className="activity-file" key={`activity-${change.change_id}`} onClick={() => void openFile(change.path)}>Read {change.path}</button>)}</details>
          {(task.context_files_used?.length || task.memory_used || task.symbols_found || task.verification_status) && <div className="assistant-context-indicators">
            {task.context_files_used?.length ? <span>{task.context_files_used.length} relevant files used</span> : null}
            {task.memory_used ? <span>{task.memory_used} project memories used</span> : null}
            {task.symbols_found ? <span>{task.symbols_found} symbols located</span> : null}
            {task.verification_status && task.verification_status !== "not_applicable" ? <span>Verification {task.verification_status}</span> : null}
          </div>}
          {task.debug_stage && task.debug_stage !== "idle" && <section className="debugging-indicator"><strong>Debugging: {task.debug_stage.replace(/_/g, " ")}</strong><span>{task.diagnostics?.length ?? 0} diagnostic(s)</span><span>Attempt {task.correction_attempt ?? 0}/{task.correction_budget?.max_total_attempts ?? 8}</span>{task.affected_files?.length ? <span>{task.affected_files.length} affected file(s)</span> : null}{task.verification_command?.length ? <code>{task.verification_command.join(" ")}</code> : null}{task.remaining_failures?.length ? <span className="error-text">{task.remaining_failures[0]}</span> : null}{task.debug_stage === "diagnosed" && <button onClick={retry}>Retry correction</button>}{task.checkpoint_available && task.status === "applied" ? <span>Undo checkpoint available</span> : null}</section>}
          {task.status === "pending_plan" && <section className="codex-plan"><strong>Plan</strong><pre>{task.plan}</pre>{task.checklist.map((item) => <div key={item.item}>[{item.status === "done" ? "x" : " "}] {item.item}</div>)}<div className="change-actions"><button onClick={() => { void api.approveAgentPlan(task.task_id).then(setTask); }}><Check size={13} />Approve</button><button onClick={() => { setInput(`Revise this plan:\n\n${task.plan}`); void stop(); }}>Edit plan</button><button onClick={() => void stop()}><X size={13} />Cancel</button></div></section>}
          {task.status === "awaiting_user" && task.question && <section className="codex-question"><p>{task.question}</p><div className="change-actions">{task.options.map((option) => <button key={option} onClick={() => { void api.answerAgent(task.task_id, option).then(setTask); }}>{option}</button>)}</div><textarea value={questionReply} onChange={(event) => setQuestionReply(event.target.value)} placeholder="Write a reply" /><button onClick={() => { if (questionReply.trim()) void api.answerAgent(task.task_id, questionReply.trim()).then(setTask); }}>Send answer</button></section>}
          {task.pending_command && <section className="codex-command"><strong>Command approval needed</strong><code>{task.pending_command.command.join(" ")}</code><label><input type="checkbox" checked={alwaysAllowCommand} onChange={(event) => setAlwaysAllowCommand(event.target.checked)} />Always allow in this workspace</label><div className="change-actions"><button onClick={() => void approveCommand()}><Check size={13} />Run</button><button onClick={() => { void api.rejectAgentCommand(task.task_id).then(setTask); }}>Skip</button></div></section>}
          {task.changes && <section className="codex-changes"><strong>{task.changes.changes.length} files changed <span>+{task.changes.changes.reduce((sum, change) => sum + change.additions, 0)} -{task.changes.changes.reduce((sum, change) => sum + change.deletions, 0)}</span></strong>{task.changes.changes.map(renderChange)}<div className="change-actions"><button onClick={() => void approve()} disabled={!pendingChanges.length}><Check size={13} />Keep all</button><button onClick={() => void reject()} disabled={!pendingChanges.length}><RotateCcw size={13} />Undo all</button>{task.changes.checkpoint_id && task.changes.changes.some((change) => change.status === "applied") && <button onClick={() => void undo()}><RotateCcw size={13} />Undo AI changes</button>}<button onClick={() => { const first = task.changes?.changes[0]; if (first) void openFile(first.path); }}>Review in editor</button></div></section>}
          {task.error && <div className="codex-error"><p>{task.error}</p><button onClick={retry}>Retry</button></div>}
        </>}
      </div>
      <div className="codex-composer">
        {imageAttachments.length > 0 && <div className="image-attachments" aria-label="Attached screenshots">{imageAttachments.map((attachment) => <div className="image-attachment" key={attachment.id}><img src={attachment.previewUrl} alt={attachment.name} /><span title={attachment.name}>{attachment.name}</span><button onClick={() => removeImageAttachment(attachment.id)} title={`Remove ${attachment.name}`}><X size={12} /></button></div>)}</div>}
        {attachmentError && <p className="attachment-error" role="alert">{attachmentError}</p>}
        <div className="context-chips">{currentContext.map((item) => <button key={item} onClick={() => setRemovedContext((items) => [...items, item])}>{item.replace(/^@(?:file:)?/, "@")} ×</button>)}</div>
        {mentionOptions.length > 0 && <div className="mention-popover">{mentionOptions.map((file) => <button key={file.path} onClick={() => attachMention(file.path)}>{file.path}</button>)}</div>}
        <textarea value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={handleKeyDown} placeholder={`Message ${AGENT_NAME}…`} disabled={busy} rows={1} />
        <div className="codex-composer-footer">
          <input ref={imageInput} className="image-input" type="file" accept="image/png,image/jpeg,image/webp" multiple onChange={(event) => { attachImages(event.target.files); event.target.value = ""; }} />
          <button onClick={() => imageInput.current?.click()} title="Attach screenshots" aria-label="Attach screenshots"><ImagePlus size={15} /></button>
          <button onClick={() => setInput((value) => `${value}@`)} title="Attach context"><Plus size={15} /></button>
          <select aria-label="Model profile" value={profile} onChange={(event) => setProfile(event.target.value)}>{(modelProfiles.length ? modelProfiles : [{ name: "general", model_id: "", purpose: "", approved: true }, { name: "coding", model_id: "", purpose: "", approved: true }, { name: "reasoning", model_id: "", purpose: "", approved: true }, { name: "planning", model_id: "", purpose: "", approved: true }]).map((item) => <option key={item.name} value={item.name} disabled={!item.approved} title={item.approved ? item.model_id : `Unavailable: ${item.model_id || "not approved"}`}>{item.name[0].toUpperCase() + item.name.slice(1)}{item.approved ? "" : " (unavailable)"}</option>)}</select>
          <span className="context-usage">{imageAttachments.length ? `${imageAttachments.length} screenshot${imageAttachments.length === 1 ? "" : "s"} attached locally` : `${currentContext.length} context item${currentContext.length === 1 ? "" : "s"}`}</span>
          {running ? <button onClick={() => void stop()} title="Stop"><Square size={15} /></button> : <button onClick={send} disabled={!input.trim()} title="Send"><Send size={15} /></button>}
        </div>
      </div>
    </aside>
  );
}
