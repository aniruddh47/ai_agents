import { useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Check, RotateCcw, Send, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { ChangeSet, MantisMode } from "../types/models";

export function EditModePanel() {
  const { mode, setMode, workspaceId, activePath, tabs, messages, addMessage } = useMantisStore();
  const [input, setInput] = useState("");
  const [proposal, setProposal] = useState<ChangeSet | null>(null);
  const [busy, setBusy] = useState(false);
  const active = tabs.find((tab) => tab.path === activePath);

  const propose = async () => {
    if (!workspaceId || !input.trim() || busy) return;
    const taskId = crypto.randomUUID();
    setBusy(true);
    try {
      const result = await api.proposeEdit({ task_id: taskId, workspace_id: workspaceId, task: input.trim(), current_file: active?.path, context_refs: active ? [`@file:${active.path}`] : [] });
      setProposal(result);
      addMessage({ id: taskId, role: "assistant", content: `Proposed ${result.changes.length} change(s): ${result.summary}`, model: result.model_used, latencyMs: result.latency_ms });
      setInput("");
    } catch (reason) {
      addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Edit proposal failed: ${reason.message}` : "Edit proposal failed." });
    } finally { setBusy(false); }
  };

  const refreshTabs = async (result: ChangeSet) => {
    if (!workspaceId) return;
    for (const change of result.changes.filter((item) => item.status === "applied")) {
      const file = await api.readFile(workspaceId, change.path);
      useMantisStore.getState().openTab({ path: file.path, content: file.content, language: file.language, dirty: false });
    }
    useMantisStore.getState().setFiles(await api.listFiles(workspaceId));
  };

  const apply = async (path?: string) => { if (!proposal) return; try { const result = await api.applyEdit(proposal.task_id, path ? [path] : []); setProposal(result); await refreshTabs(result); } catch (reason) { addMessage({ id: crypto.randomUUID(), role: "assistant", content: reason instanceof Error ? `Apply failed: ${reason.message}` : "Apply failed." }); } };
  const reject = async (path?: string) => { if (proposal) setProposal(await api.rejectEdit(proposal.task_id, path ? [path] : [])); };
  const undo = async () => { if (!proposal) return; await api.undoEdit(proposal.task_id); setProposal(null); };

  return <aside className="assistant-panel"><div className="assistant-header"><div><span className="eyebrow">MANTIS EDIT MODE</span><strong>Approval required before disk changes</strong></div><button onClick={() => setMode("ask")} title="Return to Ask mode"><X size={14} /></button></div><div className="mode-tabs">{(["ask", "plan", "edit"] as MantisMode[]).map((item) => <button key={item} className={mode === item ? "active" : ""} onClick={() => setMode(item)}>{item}</button>)}</div><div className="chat-history">{messages.slice(-4).map((message) => <article key={message.id} className={`chat-message ${message.role}`}><div className="message-label">{message.role === "user" ? "You" : "Mantis"}</div><div className="message-content">{message.content}</div></article>)}{proposal && <section className="edit-review"><div className="edit-review-header"><strong>{proposal.summary}</strong><span>{proposal.status}</span></div>{proposal.changes.map((change) => { const original = tabs.find((tab) => tab.path === change.path)?.content ?? ""; return <article className="change-card" key={change.path}><div className="change-card-title"><span>{change.path}</span><span>{change.change_type}</span></div>{change.validation_errors.length ? <p className="error-text">{change.validation_errors.join("; ")}</p> : <DiffEditor height="180px" language="plaintext" original={original} modified={change.proposed_content} theme="vs" options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on" }} />}{change.status === "pending" && !change.validation_errors.length ? <div className="change-actions"><button onClick={() => void apply(change.path)}><Check size={13} />Accept</button><button onClick={() => void reject(change.path)}><X size={13} />Reject</button></div> : <span className="change-status">{change.status}</span>}</article>; })}<div className="edit-review-footer"><button onClick={() => void apply()} disabled={proposal.status === "applied"}>Accept all</button><button onClick={() => void reject()} disabled={proposal.status === "rejected"}>Reject all</button>{proposal.status === "applied" && <button onClick={() => void undo()}><RotateCcw size={13} />Undo AI changes</button>}</div></section>}</div><div className="chat-composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} placeholder="Describe the code change..." disabled={busy || !workspaceId} /><div className="composer-footer"><span>{busy ? "Generating proposal…" : "Ctrl + Enter to send"}</span><button onClick={() => void propose()} disabled={!input.trim() || busy || !workspaceId} title="Generate proposal"><Send size={16} /></button></div></div><div className="assistant-status">GPT-OSS 20B · approval-based edits</div></aside>;
}
