import { useCallback, useEffect, useState } from "react";
import { Activity, BarChart3, CircleCheck, CircleX, Clock3, RefreshCw, X } from "lucide-react";
import { api, type UsageDashboard as UsageData } from "../services/api";

const money = (value: string | number | undefined) => `$${Number(value ?? 0).toFixed(4)}`;
const number = (value: number | undefined) => (value ?? 0).toLocaleString();
const modelName = (value: string | undefined) => {
  if (!value) return "Unknown model";
  if (value === "legacy-recorded") return "Previously recorded";
  if (["haiku", "sonnet", "opus"].includes(value.toLowerCase())) return `Claude ${value[0].toUpperCase()}${value.slice(1)}`;
  return value.replace(/^claude-/, "Claude ").replace(/-\d{8}$/, "");
};

export function UsageDashboard() {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [usage, setUsage] = useState<UsageData | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try { setUsage(await api.spending()); } catch { /* The indicator remains available if the backend is restarting. */ }
    finally { setLoading(false); }
  }, []);

  useEffect(() => {
    void refresh();
    const update = () => { void refresh(); };
    window.addEventListener("mantis:usage-updated", update);
    return () => window.removeEventListener("mantis:usage-updated", update);
  }, [refresh]);

  const spent = Number(usage?.total_cost_usd ?? 0);
  const budget = Number(usage?.limits_usd.total ?? 0);
  const budgetPercent = budget > 0 ? Math.min(100, Math.max(0, spent / budget * 100)) : 0;
  const daily = [...(usage?.daily_usage ?? [])].reverse().slice(-7);
  const maxDaily = Math.max(...daily.map((item) => Number(item.cost_usd)), 0.000001);

  return <div className="usage-dashboard">
    <button className="usage-trigger" aria-label="API usage and cost" aria-expanded={open} onClick={() => setOpen((value) => !value)} title="Show API usage and cost">
      <Activity size={13} />
      <span>{usage ? `${modelName(usage.active_model_profile)} · ${money(usage.session_cost_usd)}` : "API usage"}</span>
      <span className={`usage-status-dot ${usage?.connection_status === "configured" ? "online" : "offline"}`} />
    </button>
    {open && <section className="usage-panel" role="dialog" aria-label="API usage and cost details">
      <div className="usage-panel-header"><div><strong>API usage &amp; cost</strong><small>No extra Claude request for updates</small></div><button aria-label="Close usage panel" onClick={() => setOpen(false)}><X size={14} /></button></div>
      {loading && !usage ? <p className="usage-empty">Loading recorded usage…</p> : usage && <>
        <div className="usage-summary-grid">
          <div><small>Active model</small><strong>{modelName(usage.active_model_profile)}</strong></div>
          <div><small>API status</small><strong className={usage.connection_status === "configured" ? "usage-good" : "usage-bad"}>{usage.connection_status === "configured" ? "Enabled" : "Disabled"}</strong></div>
          <div><small>Input tokens</small><strong>{number(usage.input_tokens)}</strong></div>
          <div><small>Output tokens</small><strong>{number(usage.output_tokens)}</strong></div>
          <div><small>Total tokens</small><strong>{number(usage.total_tokens)}</strong></div>
          <div><small>Avg. latency</small><strong>{Math.round(usage.average_latency_ms)} ms</strong></div>
          <div><small>Session cost</small><strong>{money(usage.session_cost_usd)}</strong></div>
          <div><small>Today</small><strong>{money(usage.daily_cost_usd)}</strong></div>
          <div><small>Cumulative</small><strong>{money(usage.total_cost_usd)}</strong></div>
          <div><small>Requests</small><strong>{number(usage.total_requests)} <em className="usage-good">/ {number(usage.successful_requests)} ok</em></strong></div>
        </div>
        <div className="usage-budget">
          <div><span>Authorized demo budget</span><strong>{money(usage.remaining_demo_budget_usd)} remaining</strong></div>
          <div className="usage-progress"><span style={{ width: `${budgetPercent}%` }} /></div>
          <small>{money(usage.total_cost_usd)} of {money(usage.limits_usd.total)} used</small>
        </div>
        <div className="usage-credit-note"><span>Estimated purchased credits remaining</span><strong>{money(usage.estimated_remaining_purchased_credits_usd)}</strong><small>Based on the $20 reference; not an Anthropic account balance.</small></div>
        <div className="usage-section"><h3><BarChart3 size={14} /> Model breakdown</h3>{usage.model_usage.length ? usage.model_usage.map((item) => <div className="usage-model-row" key={String(item.model_id)}><span>{modelName(String(item.model_id))}</span><span>{number(Number(item.total_tokens))} tokens</span><strong>{money(String(item.cost_usd))}</strong></div>) : <p className="usage-empty">No recorded model usage yet.</p>}</div>
        <div className="usage-section"><h3><BarChart3 size={14} /> Daily usage</h3>{daily.length ? <div className="usage-chart">{daily.map((item) => <div className="usage-chart-column" key={item.day}><span title={`${item.day}: ${money(item.cost_usd)}`} style={{ height: `${Math.max(5, Number(item.cost_usd) / maxDaily * 100)}%` }} /><small>{item.day.slice(5)}</small></div>)}</div> : <p className="usage-empty">No daily history yet.</p>}</div>
        <div className="usage-section"><h3><Clock3 size={14} /> Request history</h3>{usage.request_history.length ? <div className="usage-history">{usage.request_history.slice(0, 12).map((item) => <div className="usage-history-row" key={item.request_id}><span className={item.status === "succeeded" ? "usage-good" : item.status === "failed" ? "usage-bad" : ""}>{item.status === "succeeded" ? <CircleCheck size={12} /> : item.status === "failed" ? <CircleX size={12} /> : <Clock3 size={12} />}</span><span>{modelName(item.model_id)} · {new Date(item.started_at).toLocaleTimeString()}</span><span>{number(item.total_tokens)} tok</span><strong>{money(item.cost_usd)}</strong></div>)}</div> : <p className="usage-empty">No request history recorded yet.</p>}</div>
      </>}
      <button className="usage-refresh" onClick={() => void refresh()} disabled={loading}><RefreshCw size={13} />{loading ? "Refreshing…" : "Refresh recorded usage"}</button>
    </section>}
  </div>;
}
