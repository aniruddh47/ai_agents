import { useState } from "react";
import { Check, Send, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { MantisMode } from "../types/models";

export function AgentModePanel() {
  const { mode, setMode, workspaceId, activePath, tabs } = useMantisStore();
  const [input, setInput] = useState("");
  const [task, setTask] = useState<Awaited<ReturnType<typeof api.startAgent>> | null>(null);
  const [busy, setBusy] = useState(false);
  const active = tabs.find((tab) => tab.path === activePath);
  const start = async () => { if (!workspaceId || !input.trim() || busy) return; setBusy(true); try { setTask(await api.startAgent({ task_id: crypto.randomUUID(), workspace_id: workspaceId, task: input.trim(), current_file: active?.path, context_refs: active ? [`@file:${active.path}`] : [] })); setInput(""); } finally { setBusy(false); } };
  return <aside className="assistant-panel"><div className="assistant-header"><div><span className="eyebrow">MANTIS AGENT MODE</span><strong>Tool-assisted workflow</strong></div><button onClick={() => setMode("ask")} title="Return to Ask mode"><X size={14} /></button></div><div className="mode-tabs">{(["ask", "plan", "edit", "agent"] as MantisMode[]).map((item) => <button key={item} className={mode === item ? "active" : ""} disabled={item !== "agent"} onClick={() => setMode(item)}>{item}</button>)}</div><div className="chat-history">{task ? <><div className="agent-progress">{task.progress.map((step) => <div key={step}><span className="status-dot online" />{step}</div>)}</div>{task.plan && <article className="agent-plan"><strong>Plan</strong><p>{task.plan}</p></article>}{task.changes && <article className="agent-approval"><strong>Approval required</strong>{task.changes.changes.map((change) => <div className="change-card-title" key={change.path}><span>{change.path}</span><span>{change.change_type}</span></div>)}<button onClick={() => void api.approveAgent(task.task_id)} disabled={task.status !== "pending_approval"}><Check size={13} />Approve changes</button></article>}</> : <div className="assistant-empty"><p>Agent Mode inspects the authorized workspace, creates a plan, and waits for approval before changes.</p></div>}</div><div className="chat-composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} placeholder="Describe a multi-step development task..." disabled={busy || !workspaceId} /><div className="composer-footer"><span>{busy ? "Agent working…" : "Approval required before changes"}</span><button onClick={() => void start()} disabled={!input.trim() || busy || !workspaceId}><Send size={16} /></button></div></div><div className="assistant-status">GPT-OSS 20B · bounded LangGraph workflow</div></aside>;
}
