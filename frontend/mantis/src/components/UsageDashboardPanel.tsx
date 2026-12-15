import { useEffect, useState, type FormEvent } from "react";
import { api, type UsageSummary, type UsageTotals } from "../services/api";
import { Coins, RefreshCw } from "lucide-react";

const usd = (value: number) => new Intl.NumberFormat(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 4 }).format(value);
const number = (value: number) => new Intl.NumberFormat().format(value);

function Stat({ label, value }: { label: string; value: string }) { return <div className="usage-stat"><span>{label}</span><strong>{value}</strong></div>; }

function UsageCard({ title, data }: { title: string; data: UsageTotals }) {
  return <section className="usage-card"><h3>{title}</h3><div className="usage-stats">
    <Stat label="API calls" value={number(data.api_calls)} /><Stat label="Input tokens" value={number(data.input_tokens)} /><Stat label="Output tokens" value={number(data.output_tokens)} />
    <Stat label="Cache writes / reads" value={`${number(data.cache_creation_tokens)} / ${number(data.cache_read_tokens)}`} /><Stat label="Estimated cost" value={usd(data.cost_usd)} /><Stat label="Cache savings" value={usd(data.cache_savings_usd)} />
  </div></section>;
}

export function UsageDashboardPanel() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const refresh = async () => { try { setUsage(await api.usage()); setError(""); } catch (reason) { setError(reason instanceof Error ? reason.message : "Usage data could not be loaded."); } };
  useEffect(() => { void refresh(); }, []);
  const saveBudget = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); const form = new FormData(event.currentTarget); setSaving(true);
    try { await api.updateUsageBudget(Number(form.get("daily")), Number(form.get("monthly")), Number(form.get("warning"))); await refresh(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Budget could not be saved."); }
    finally { setSaving(false); }
  };
  return <section className="usage-dashboard" aria-label="AI usage dashboard"><header><div><Coins size={18} /><div><h2>AI Usage</h2><p>Claude API tokens, estimated spend, and prompt cache savings.</p></div></div><button onClick={() => void refresh()} aria-label="Refresh usage"><RefreshCw size={15} /></button></header>
    {error && <p className="usage-error" role="alert">{error}</p>}{usage && <>
      {(usage.daily_warning || usage.monthly_warning) && <p className="usage-warning" role="status">Spending is at or above the configured warning threshold.{usage.daily_limit_reached || usage.monthly_limit_reached ? " A spend limit has been reached; new Claude requests are blocked." : ""}</p>}
      <div className="usage-cards"><UsageCard title="Today" data={usage.today} /><UsageCard title="This month" data={usage.month} /><UsageCard title="All time" data={usage.all_time} /></div>
      <section className="usage-card"><h3>Model usage</h3>{usage.models.length ? <div className="usage-models">{usage.models.map((model) => <div key={model.model}><strong>{model.model}</strong><span>{number(model.api_calls)} calls · {number(model.input_tokens + model.output_tokens)} tokens · {usd(model.cost_usd)}</span></div>)}</div> : <p>No Claude usage recorded yet.</p>}</section>
      <form className="usage-card usage-budget" onSubmit={(event) => void saveBudget(event)}><h3>Spending limits</h3><p>Set 0 to leave a limit disabled. Limits are enforced before new requests.</p><label>Daily limit (USD)<input name="daily" type="number" min="0" step="0.01" defaultValue={usage.budget.daily_limit} /></label><label>Monthly limit (USD)<input name="monthly" type="number" min="0" step="0.01" defaultValue={usage.budget.monthly_limit} /></label><label>Warning at (%)<input name="warning" type="number" min="1" max="100" defaultValue={usage.budget.warning_percent} /></label><button disabled={saving}>{saving ? "Saving…" : "Save limits"}</button></form>
    </>}</section>;
}
