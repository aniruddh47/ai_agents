import { useEffect, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Check, RotateCcw, Send, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import { fileLanguage } from "../utils/fileLanguage";
import type { ChangeSet, MantisMode } from "../types/models";

export function EditModePanel() {
  const { mode, setMode, workspaceId, activePath, tabs, selection, messages, addMessage, showExcluded } = useMantisStore();
  const [input, setInput] = useState("");
  const [proposal, setProposal] = useState<ChangeSet | null>(null);
  const [originals, setOriginals] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const active = tabs.find((tab) => tab.path === activePath);

  useEffect(() => {
    const receive = (event: Event) => {
      const code = (event as CustomEvent<{ code?: string }>).detail?.code;
      if (code) setInput(`Review and apply this proposed code through the approval flow:\n\n${code}`);
    };
    window.addEventListener("mantis:edit-request", receive);
    return () => window.removeEventListener("mantis:edit-request", receive);
  }, []);

  useEffect(() => {
    if (!proposal || !workspaceId) return;
    let cancelled = false;
    void Promise.all(proposal.changes.map(async (change) => {
      if (change.change_type === "create") return [change.path, ""] as const;
      try {
        const file = await api.readFile(workspaceId, change.path);
        return [change.path, file.content] as const;
      } catch {
        return [change.path, ""] as const;
      }
    })).then((entries) => { if (!cancelled) setOriginals(Object.fromEntries(entries)); });
    return () => { cancelled = true; };
  }, [proposal, workspaceId]);

  const propose = async () => {
    if (!workspaceId || !input.trim() || busy) return;
    const taskId = crypto.randomUUID();
    setBusy(true);
    const userMessage = { id: taskId, role: "user" as const, content: input.trim() };
    try {
      await addMessage(userMessage);
      const result = await api.proposeEdit({
        task_id: taskId,
        workspace_id: workspaceId,
        task: input.trim(),
        current_file: active?.path,
        current_content: active?.content,
        selection: selection || undefined,
        context_refs: active ? [`@file:${active.path}`] : ["@workspace"],
      });
      setProposal(result);
      const assistantMessage = { id: crypto.randomUUID(), role: "assistant" as const, content: `Proposed ${result.changes.length} change(s): ${result.summary}`, model: result.model_used, latencyMs: result.latency_ms };
      await addMessage(assistantMessage);
      setInput("");
    } catch (reason) {
      const errorMessage = { id: crypto.randomUUID(), role: "assistant" as const, content: reason instanceof Error ? `Edit proposal failed: ${reason.message}` : "Edit proposal failed." };
      await addMessage(errorMessage);
    } finally { setBusy(false); }
  };

  const refreshTabs = async (result: ChangeSet) => {
    if (!workspaceId) return;
    for (const change of result.changes.filter((item) => item.status === "applied")) {
      if (change.change_type === "create") {
        const file = await api.readFile(workspaceId, change.path);
        useMantisStore.getState().replaceTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
      } else {
        const file = await api.readFile(workspaceId, change.path);
        useMantisStore.getState().replaceTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
      }
    }
    useMantisStore.getState().setFiles(await api.listFiles(workspaceId, showExcluded));
  };

  const apply = async (path?: string) => {
    if (!proposal) return;
    try {
      const selected = path ? [path] : proposal.changes.filter((change) => change.status === "pending").map((change) => change.path);
      const unsavedPaths = tabs.filter((tab) => tab.dirty).map((tab) => tab.path);
      const result = await api.applyEdit(proposal.task_id, selected, unsavedPaths);
      setProposal(result);
      await refreshTabs(result);
      useMantisStore.getState().refreshGit();
    } catch (reason) {
      await addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Apply failed: ${reason.message}` : "Apply failed." });
    }
  };

  const reject = async (path?: string) => {
    if (!proposal) return;
    try { setProposal(await api.rejectEdit(proposal.task_id, path ? [path] : [])); }
    catch (reason) { await addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Reject failed: ${reason.message}` : "Reject failed." }); }
  };

  const undo = async () => {
    if (!proposal) return;
    try {
      await api.undoEdit(proposal.task_id);
      for (const change of proposal.changes.filter((item) => item.status === "applied")) {
        if (change.change_type === "create") useMantisStore.getState().removeTabsUnder(change.path);
        else if (workspaceId) {
          const file = await api.readFile(workspaceId, change.path);
          useMantisStore.getState().replaceTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
        }
      }
      if (workspaceId) useMantisStore.getState().setFiles(await api.listFiles(workspaceId, showExcluded));
      useMantisStore.getState().refreshGit();
      setProposal(null);
    } catch (reason) { await addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Undo failed: ${reason.message}` : "Undo failed." }); }
  };

  return <aside className="assistant-panel"><div className="assistant-header"><div><span className="eyebrow">MANTIS EDIT MODE</span><strong>Approval required before disk changes</strong></div><button onClick={() => setMode("ask")} title="Return to Ask mode"><X size={14} /></button></div><div className="mode-tabs">{(["ask", "plan", "edit"] as MantisMode[]).map((item) => <button key={item} className={mode === item ? "active" : ""} onClick={() => setMode(item)}>{item}</button>)}</div><div className="chat-history">{messages.slice(-4).map((message) => <article key={message.id} className={`chat-message ${message.role}`}><div className="message-label">{message.role === "user" ? "You" : "Mantis"}</div><div className="message-content">{message.content}</div></article>)}{proposal && <section className="edit-review"><div className="edit-review-header"><strong>{proposal.summary}</strong><span>{proposal.status}</span></div><div className="agent-progress">{proposal.progress.map((step) => <div key={step}><span className="status-dot online" />{step}</div>)}</div>{proposal.changes.map((change) => { const original = originals[change.path] ?? (tabs.find((tab) => tab.path === change.path)?.content ?? ""); return <article className="change-card" key={change.change_id}><div className="change-card-title"><span>{change.path}</span><span>{change.change_type} · +{change.additions} / -{change.deletions}</span></div>{change.validation_errors.length ? <p className="error-text">{change.validation_errors.join("; ")}</p> : <DiffEditor height="180px" language={fileLanguage(change.path)} original={original} modified={change.proposed_content} theme="vs" options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on" }} />}{change.status === "pending" && !change.validation_errors.length ? <div className="change-actions"><button onClick={() => void apply(change.path)}><Check size={13} />Accept</button><button onClick={() => void reject(change.path)}><X size={13} />Reject</button></div> : <span className="change-status">{change.status}</span>}</article>; })}<div className="edit-review-footer"><button onClick={() => void apply()} disabled={!proposal.changes.some((change) => change.status === "pending" && !change.validation_errors.length)}><Check size={13} />Accept all</button><button onClick={() => void reject()} disabled={!proposal.changes.some((change) => change.status === "pending")}><X size={13} />Reject all</button>{proposal.checkpoint_id && proposal.changes.some((change) => change.status === "applied") && <button onClick={() => void undo()}><RotateCcw size={13} />Undo AI changes</button>}</div></section>}</div><div className="chat-composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) void propose(); }} placeholder="Describe the code change..." disabled={busy || !workspaceId} /><div className="composer-footer"><span>{busy ? "Generating proposal…" : "Ctrl + Enter to send"}</span><button onClick={() => void propose()} disabled={!input.trim() || busy || !workspaceId} title="Generate proposal"><Send size={16} /></button></div></div><div className="assistant-status">GPT-OSS 20B · approval-based edits</div></aside>;
}
