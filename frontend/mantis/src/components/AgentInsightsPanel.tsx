import { useCallback, useEffect, useState } from "react";
import { Activity, Brain, Clock3, RefreshCw, RotateCcw, Save } from "lucide-react";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";
import type { AgentMetrics, AgentTask, AgentTaskHistory } from "../types/models";

const emptyMetrics: AgentMetrics = {
  total_tasks: 0, completed_tasks: 0, completion_rate: 0, test_pass_rate: null,
  average_response_ms: 0, average_execution_ms: 0, retry_count: 0,
  failed_tool_calls: 0, token_usage: {}, api_failures: 0, failed_tasks: 0,
};

function formatDuration(value: number): string {
  return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
}

export function AgentInsightsPanel() {
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const conversationId = useMantisStore((state) => state.conversationId);
  const [metrics, setMetrics] = useState<AgentMetrics>(emptyMetrics);
  const [tasks, setTasks] = useState<AgentTaskHistory[]>([]);
  const [memory, setMemory] = useState("");
  const [projectProfile, setProjectProfile] = useState("");
  const [updatedAt, setUpdatedAt] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [continued, setContinued] = useState<AgentTask | null>(null);

  const refresh = useCallback(async () => {
    if (!workspaceId) return;
    setLoading(true);
    setError("");
    try {
      const [insights, projectMemory] = await Promise.all([api.agentInsights(workspaceId), api.projectMemory(workspaceId)]);
      setMetrics(insights.metrics);
      setTasks(insights.tasks);
      setMemory(projectMemory.content);
      setProjectProfile(projectMemory.project_profile ?? "");
      setUpdatedAt(projectMemory.updated_at);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load agent history");
    } finally {
      setLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const saveMemory = async () => {
    if (!workspaceId) return;
    setSaving(true);
    setError("");
    try {
      const result = await api.saveProjectMemory(workspaceId, memory);
      setMemory(result.content);
      setUpdatedAt(result.updated_at);
      setNotice("Project memory saved.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save project memory");
    } finally {
      setSaving(false);
    }
  };

  const continueTask = async (task: AgentTaskHistory) => {
    if (!workspaceId) return;
    setError("");
    try {
      const started = await api.continueAgentTask(workspaceId, task.task_id, globalThis.crypto?.randomUUID?.() ?? `continue-${Date.now()}`, conversationId ?? undefined);
      setContinued(started);
      setNotice(`Continuation started: ${started.task_id}`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not continue task");
    }
  };

  if (!workspaceId) return <section className="agent-insights-panel"><div className="panel-heading"><span>Agent insights</span></div><p className="empty-panel">Open a project workspace to view its memory and task history.</p></section>;

  return <section className="agent-insights-panel">
    <header className="panel-heading"><span><Activity size={15} /> Agent insights</span><button onClick={() => void refresh()} disabled={loading} title="Refresh metrics and history"><RefreshCw size={14} /></button></header>
    {error && <p className="error-text">{error}</p>}
    {notice && <p className="settings-result">{notice}</p>}
    {continued && <p className="agent-insights-continuation">Continuation: {continued.status} · {continued.task_id}</p>}

    <div className="agent-insights-metrics">
      <article><strong>{metrics.total_tasks}</strong><span>Tasks</span></article>
      <article><strong>{Math.round(metrics.completion_rate * 100)}%</strong><span>Completed</span></article>
      <article><strong>{metrics.test_pass_rate === null ? "—" : `${Math.round(metrics.test_pass_rate * 100)}%`}</strong><span>Check pass rate</span></article>
      <article><strong>{formatDuration(metrics.average_response_ms)}</strong><span>Avg agent time</span></article>
      <article><strong>{formatDuration(metrics.average_execution_ms)}</strong><span>Avg check time</span></article>
      <article><strong>{metrics.retry_count}</strong><span>Repair attempts</span></article>
      <article><strong>{metrics.failed_tool_calls}</strong><span>Tool failures</span></article>
      <article><strong>{metrics.api_failures}</strong><span>API failures</span></article>
      <article><strong>{metrics.token_usage.total_tokens ?? 0}</strong><span>Tokens</span></article>
    </div>

    <div className="agent-insights-section">
      <div className="agent-insights-section-title"><strong><Brain size={14} /> Project memory</strong><small>{updatedAt ? `Updated ${new Date(updatedAt).toLocaleString()}` : "No saved memory"}</small></div>
      <p>Project decisions and notes are scoped to this workspace profile. Notes linked to changed files are excluded from agent context.</p>
      <details className="agent-project-profile"><summary>Detected project profile</summary><pre>{projectProfile || "No project profile has been detected yet."}</pre></details>
      <textarea value={memory} onChange={(event) => { setMemory(event.target.value); setNotice(""); }} maxLength={20000} placeholder="Add architecture notes, conventions, API decisions, or known issues…" />
      <div className="agent-insights-actions"><small>{memory.length}/20000 characters</small><button onClick={() => void saveMemory()} disabled={saving}>{saving ? "Saving…" : <><Save size={13} /> Save memory</>}</button></div>
    </div>

    <div className="agent-insights-section">
      <div className="agent-insights-section-title"><strong><Clock3 size={14} /> Task history</strong><small>{tasks.length} recent tasks</small></div>
      {tasks.length === 0 ? <p className="empty-panel">No tasks recorded for this project profile.</p> : <div className="agent-insights-task-list">{tasks.map((task) => <details key={task.task_id} className={`agent-history-task ${task.status === "failed" ? "failed" : ""}`}>
        <summary><span className={`agent-history-status status-${task.status}`}>{task.status.replace(/_/g, " ")}</span><strong>{task.task}</strong><small>{new Date(task.updated_at).toLocaleString()}</small></summary>
        <p>{task.summary || "No summary recorded."}</p>
        <div className="agent-history-facts"><span><Clock3 size={12} /> {formatDuration(task.duration_ms)}</span><span>{task.retries} repairs</span><span>{task.token_usage.total_tokens ?? 0} tokens</span><span>{task.failed_tool_calls} tool failures</span></div>
        {task.modified_files.length > 0 && <p><strong>Files:</strong> {task.modified_files.join(", ")}</p>}
        {task.unresolved_error && <pre className="agent-history-error">{task.unresolved_error}</pre>}
        {task.command_result && <details className="agent-history-command"><summary>Last command · {task.command_result.status ?? `exit ${task.command_result.exit_code ?? "none"}`}</summary><code>{task.command_result.command.join(" ")}</code>{task.command_result.stdout && <pre>{task.command_result.stdout}</pre>}{task.command_result.stderr && <pre>{task.command_result.stderr}</pre>}</details>}
        <div className="agent-history-evaluation"><strong>Evaluation from recorded evidence</strong><span>Correctness: {task.evaluation.code_correctness}</span><span>Project compatibility: {task.evaluation.project_compatibility}</span><span>Checks: {task.evaluation.tests_passed} passed · {task.evaluation.tests_failed} failed</span>{task.evaluation.evidence.map((item) => <small key={item}>{item}</small>)}{task.evaluation.remaining_limitations.map((item) => <small key={item}>Limitation: {item}</small>)}</div>
        <button className="agent-history-continue" onClick={() => void continueTask(task)}><RotateCcw size={13} /> Continue task</button>
      </details>)}</div>}
    </div>
  </section>;
}
