import { useEffect, useState } from "react";
import { CircleCheck, CircleX, LoaderCircle, RefreshCw } from "lucide-react";
import { api, checkModelHealth } from "../services/api";

type StatusState = "checking" | "online" | "offline" | "disabled" | "not_checked";

function StatusIcon({ status }: { status: StatusState }) {
  if (status === "checking") return <LoaderCircle className="status-icon status-icon-checking" size={14} />;
  if (status === "online") return <CircleCheck className="status-icon status-icon-online" size={14} />;
  if (status === "offline") return <CircleX className="status-icon status-icon-offline" size={14} />;
  return <span className="status-icon status-icon-unchecked" />;
}

export function RuntimeStatus() {
  const [open, setOpen] = useState(false);
  const [backend, setBackend] = useState<StatusState>("checking");
  const [model, setModel] = useState<StatusState>("not_checked");
  const [modelCause, setModelCause] = useState("");
  const [provider, setProvider] = useState("Model");

  const refresh = async () => {
    setBackend("checking");
    setModel("checking");
    setModelCause("");
    const [backendResult, modelResult] = await Promise.allSettled([api.health(), checkModelHealth(true)]);
    setBackend(backendResult.status === "fulfilled" ? "online" : "offline");
    if (backendResult.status === "fulfilled" && backendResult.value.provider) {
      const value = backendResult.value.provider;
      setProvider(`${value[0].toUpperCase()}${value.slice(1)}`);
    }
    if (modelResult.status === "fulfilled" && modelResult.value.status === "ok") {
      setModel("online");
    } else {
      setModel(modelResult.status === "fulfilled" && modelResult.value.status === "disabled" ? "disabled" : "offline");
      setModelCause(modelResult.status === "fulfilled" ? modelResult.value.cause ?? "Model unavailable" : modelResult.reason instanceof Error ? modelResult.reason.message : "Model health check failed");
    }
  };

  useEffect(() => {
    let mounted = true;
    const checkBackend = () => {
      void api.health().then(() => { if (mounted) setBackend("online"); }).catch(() => { if (mounted) setBackend("offline"); });
    };
    checkBackend();
    const interval = window.setInterval(checkBackend, 5000);
    return () => { mounted = false; window.clearInterval(interval); };
  }, []);

  const overall: StatusState = backend === "checking" || model === "checking" ? "checking" : backend === "offline" || model === "offline" ? "offline" : model === "disabled" ? "disabled" : model === "not_checked" ? "not_checked" : "online";
  const overallLabel = backend === "offline"
    ? "Backend unavailable"
    : model === "offline"
      ? "Model unavailable"
      : model === "disabled"
        ? "Claude live calls disabled"
      : overall === "online"
        ? "Services online"
        : model === "not_checked"
          ? "Backend online"
          : "Checking services";
  const modelDetail = model === "online" ? "API reachable" : model === "offline" ? modelCause || "API unavailable" : model === "checking" ? "Checking API…" : "Not checked";

  return <div className="runtime-status">
    <button className="runtime-status-trigger" aria-label="System status" aria-expanded={open} onClick={() => setOpen((value) => !value)} title="Show frontend, backend, and API status">
      <span className={`status-dot ${overall === "online" ? "online" : overall === "offline" ? "offline" : "checking"}`} />
      <span>{overallLabel}</span>
    </button>
    {open && <div className="runtime-status-popover" role="status" aria-label="System status details">
      <strong>System status</strong>
      <div className="runtime-status-row"><StatusIcon status="online" /><span className="runtime-status-label">Frontend</span><span className="runtime-status-detail">Connected</span></div>
      <div className="runtime-status-row"><StatusIcon status={backend} /><span className="runtime-status-label">Backend</span><span className="runtime-status-detail">{backend === "online" ? "Connected" : backend === "offline" ? "Unavailable" : "Checking…"}</span></div>
      <div className="runtime-status-row"><StatusIcon status={model} /><span className="runtime-status-label">{provider} API</span><span className="runtime-status-detail" title={modelDetail}>{modelDetail}</span></div>
      {(model === "offline" || model === "disabled") && modelCause && <p className="runtime-status-cause" title={modelCause}>{modelCause}</p>}
      <button className="runtime-status-refresh" onClick={() => void refresh()} disabled={backend === "checking" || model === "checking"}><RefreshCw size={13} />{model === "not_checked" ? "Check API and refresh" : "Refresh status"}</button>
    </div>}
  </div>;
}
