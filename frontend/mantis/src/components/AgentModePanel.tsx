import { useEffect, useMemo, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import { Check, RotateCcw, Send, Square, Terminal, X } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import { fileLanguage } from "../utils/fileLanguage";
import { approvedContent, pendingAgentPaths } from "../utils/agentReview";
import type { AgentTask, MantisMode } from "../types/models";

export function AgentModePanel() {
  const { mode, setMode, workspaceId, activePath, tabs, showExcluded, refreshGit } = useMantisStore();
  const [input, setInput] = useState("");
  const [task, setTask] = useState<AgentTask | null>(null);
  const [originals, setOriginals] = useState<Record<string, string>>({});
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [starting, setStarting] = useState(false);
  const active = tabs.find((tab) => tab.path === activePath);
  const taskId = task?.task_id;
  const running = task?.status === "running";
  const busy = starting || running || task?.status === "pending_command" || task?.status === "pending_plan" || task?.status === "awaiting_user";
  const pendingChanges = useMemo(() => task ? task.changes?.changes.filter((change) => pendingAgentPaths(task).includes(change.path)) ?? [] : [], [task]);

  useEffect(() => {
    if (!taskId || (!running && task?.status !== "pending_command")) return;
    const source = typeof EventSource === "undefined" ? null : new EventSource(api.agentEventsUrl(taskId));
    if (!source) {
      const timer = window.setInterval(() => void api.getAgent(taskId).then(setTask).catch(() => undefined), 500);
      return () => window.clearInterval(timer);
    }
    source.onmessage = (event) => {
      try { setTask(JSON.parse(event.data) as AgentTask); } catch { /* ignore malformed event */ }
    };
    source.onerror = () => source.close();
    return () => source.close();
  }, [taskId, running, task?.status]);

  useEffect(() => {
    const changes = task?.changes?.changes;
    if (!workspaceId || !changes?.length) return;
    let cancelled = false;
    void Promise.all(changes.map(async (change) => {
      if (change.change_type === "create") return [change.path, ""] as const;
      try {
        const file = await api.readFile(workspaceId, change.path);
        return [change.path, file.content] as const;
      } catch { return [change.path, ""] as const; }
    })).then((entries) => {
      if (cancelled) return;
      const nextOriginals = Object.fromEntries(entries);
      setOriginals(nextOriginals);
      setDrafts(Object.fromEntries(changes.map((change) => [change.path, change.proposed_content])));
    });
    return () => { cancelled = true; };
  }, [task?.changes, workspaceId]);

  const refreshWorkspace = async (next: AgentTask) => {
    if (!workspaceId) return;
    const applied = next.changes?.changes.filter((change) => change.status === "applied") ?? [];
    for (const change of applied) {
      try {
        const file = await api.readFile(workspaceId, change.path);
        useMantisStore.getState().replaceTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
      } catch { /* Explorer refresh still reflects the disk state. */ }
    }
    useMantisStore.getState().setFiles(await api.listFiles(workspaceId, showExcluded));
    refreshGit();
  };

  const start = async () => {
    if (!workspaceId || !input.trim() || busy) return;
    setStarting(true);
    try {
      setTask(await api.startAgent({
        task_id: crypto.randomUUID(),
        workspace_id: workspaceId,
        task: input.trim(),
        current_file: active?.path,
        selection: useMantisStore.getState().selection || undefined,
        context_refs: active ? [`@file:${active.path}`] : ["@workspace"],
      }));
      setInput("");
    } catch (error) {
      window.alert(error instanceof Error ? error.message : "Could not start the agent");
    } finally { setStarting(false); }
  };

  const approve = async (path?: string) => {
    if (!taskId) return;
    const paths = path ? [path] : pendingChanges.map((change) => change.path);
    const contentByPath = approvedContent(paths, drafts);
    try {
      const next = await api.approveAgent(taskId, paths, contentByPath);
      setTask(next);
      await refreshWorkspace(next);
    } catch (error) { window.alert(error instanceof Error ? error.message : "Could not apply the approved changes"); }
  };

  const reject = async (path?: string) => {
    if (!taskId) return;
    try { setTask(await api.rejectAgent(taskId, path ? [path] : [])); }
    catch (error) { window.alert(error instanceof Error ? error.message : "Could not reject the changes"); }
  };

  const cancel = async () => { if (taskId) setTask(await api.cancelAgent(taskId)); };
  const undo = async () => {
    if (!taskId) return;
    try {
      const next = await api.undoAgent(taskId);
      setTask(next);
      if (workspaceId) {
        for (const change of next.changes?.changes ?? []) {
          if (change.change_type === "create") useMantisStore.getState().removeTabsUnder(change.path);
          else {
            try {
              const file = await api.readFile(workspaceId, change.path);
              useMantisStore.getState().replaceTab({ path: file.path, content: file.content, language: file.language, dirty: false, kind: "text" });
            } catch { /* file may have been intentionally removed */ }
          }
        }
        useMantisStore.getState().setFiles(await api.listFiles(workspaceId, showExcluded));
      }
      refreshGit();
    } catch (error) { window.alert(error instanceof Error ? error.message : "Could not undo the AI checkpoint"); }
  };

  const approveCommand = async () => { if (taskId) setTask(await api.approveAgentCommand(taskId)); };
  const rejectCommand = async () => { if (taskId) setTask(await api.rejectAgentCommand(taskId)); };

  return (
    <aside className="assistant-panel">
      <div className="assistant-header"><div><span className="eyebrow">MANTIS AGENT MODE</span><strong>Reads, plans and stages edits</strong></div><button onClick={() => setMode("ask")} title="Return to Ask mode"><X size={14} /></button></div>
      <div className="mode-tabs">{(["ask", "plan", "edit", "agent"] as MantisMode[]).map((item) => <button key={item} className={mode === item ? "active" : ""} disabled={item !== "agent"} onClick={() => setMode(item)}>{item}</button>)}</div>
      <div className="chat-history">
        {task ? <>
          <div className="agent-progress">{task.progress.map((step, index) => <div key={`${index}-${step}`}><span className={`status-dot ${running && index === task.progress.length - 1 ? "" : "online"}`} />{step}</div>)}</div>
          {task.error && <article className="agent-plan"><strong>Failed</strong><p>{task.error}</p></article>}
          {task.status === "pending_plan" && <article className="agent-plan"><strong>Plan ready for approval</strong><pre>{task.plan}</pre><div className="change-actions"><button onClick={() => taskId && void api.approveAgentPlan(taskId)}><Check size={13} />Approve plan</button><button onClick={() => void cancel()}><X size={13} />Cancel</button></div></article>}
          {task.status === "awaiting_user" && task.question && <article className="agent-plan"><strong>Clarification needed</strong><p>{task.question}</p><div className="change-actions">{task.options.map((option) => <button key={option} onClick={() => taskId && void api.answerAgent(taskId, option)}>{option}</button>)}</div></article>}
          {task.checklist.length > 0 && <article className="agent-plan"><strong>Checklist</strong>{task.checklist.map((item) => <div key={item.item}>☐ {item.item}</div>)}</article>}
          {task.plan && <article className="agent-plan"><strong>Summary</strong><p>{task.plan}</p></article>}
          {task.pending_command && <article className="agent-approval"><strong><Terminal size={13} /> Command approval required</strong><code>{task.pending_command.command.join(" ")}</code><div className="change-actions"><button onClick={() => void approveCommand()}><Check size={13} />Approve command</button><button onClick={() => void rejectCommand()}><X size={13} />Reject</button></div></article>}
          {task.command_result && <details className="agent-plan"><summary>Command result ({task.command_result.exit_code ?? "stopped"})</summary><pre>{task.command_result.stdout || task.command_result.stderr || "(no output)"}</pre></details>}
          {task.changes && <article className="agent-approval"><strong>{task.status === "applied" ? "Changes applied" : "Review staged changes"}</strong>{task.changes.changes.map((change) => { const original = originals[change.path] ?? ""; const modified = drafts[change.path] ?? change.proposed_content; return <div className="change-card" key={change.change_id}><div className="change-card-title"><span>{change.path}</span><span>{change.change_type} +{change.additions} -{change.deletions}</span></div>{change.validation_errors.length ? <p className="error-text">{change.validation_errors.join("; ")}</p> : <><DiffEditor height="190px" language={fileLanguage(change.path)} original={original} modified={modified} theme="vs" options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true, wordWrap: "on" }} /><textarea className="agent-edit-buffer" aria-label={`Edit proposed ${change.path}`} value={modified} onChange={(event) => setDrafts((current) => ({ ...current, [change.path]: event.target.value }))} /></>}{change.status === "pending" && !change.validation_errors.length && <div className="change-actions"><button onClick={() => void approve(change.path)}><Check size={13} />Accept file</button><button onClick={() => void reject(change.path)}><X size={13} />Reject file</button></div>}<span className="change-status">{change.status}</span></div>; })}<div className="edit-review-footer"><button onClick={() => void approve()} disabled={!pendingChanges.length}><Check size={13} />Accept all</button><button onClick={() => void reject()} disabled={!task.changes.changes.some((change) => change.status === "pending")}><X size={13} />Reject all</button>{task.changes.checkpoint_id && task.changes.changes.some((change) => change.status === "applied") && <button onClick={() => void undo()}><RotateCcw size={13} />Undo AI changes</button>}</div></article>}
        </> : <div className="assistant-empty"><p>Describe a task. The agent reads your code, stages edits, and waits for approval before anything is written.</p></div>}
      </div>
      <div className="chat-composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} placeholder="Describe a development task..." disabled={busy || !workspaceId} /><div className="composer-footer"><span>{busy ? "Agent working…" : "Approval required before changes"}</span>{running ? <button onClick={() => void cancel()} title="Stop the agent"><Square size={16} /></button> : <button onClick={() => void start()} disabled={!input.trim() || busy || !workspaceId}><Send size={16} /></button>}</div></div>
      <div className="assistant-status">GPT-OSS 20B · model-driven tool loop</div>
    </aside>
  );
}
