import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Activity, Play, RefreshCw } from "lucide-react";
import { api } from "../services/api";
import { websocketProtocols } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

type TestDiscovery = Awaited<ReturnType<typeof api.discoverTests>>;
type GraphData = Awaited<ReturnType<typeof api.dependencyGraph>>;

export function DeveloperToolsPanel() {
  const workspaceId = useMantisStore((state) => state.workspaceId);
  const workspacePath = useMantisStore((state) => state.workspacePath);
  const activePath = useMantisStore((state) => state.activePath);
  const activeTab = useMantisStore((state) => state.tabs.find((tab) => tab.path === state.activePath));
  const hasUnsavedChanges = useMantisStore((state) => state.tabs.some((tab) => tab.dirty));
  const [tool, setTool] = useState<"tests" | "graph" | "preview" | "api" | "database" | "debugger">("tests");
  const [tests, setTests] = useState<TestDiscovery | null>(null);
  const [graph, setGraph] = useState<GraphData | null>(null);
  const [selectedFile, setSelectedFile] = useState("");
  const [selectedCase, setSelectedCase] = useState("");
  const [filter, setFilter] = useState("");
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.runTests>> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof api.previewStatus>> | null>(null);
  const [previewDetected, setPreviewDetected] = useState<Awaited<ReturnType<typeof api.detectPreview>> | null>(null);
  const [connections, setConnections] = useState<Array<{ id: string; name: string; host: string; database: string; read_only: boolean; status: string }>>([]);
  const [connectionId, setConnectionId] = useState("");
  const [dbConfig, setDbConfig] = useState({ name: "", host: "localhost", port: 5432, database: "", username: "", password: "", read_only: true });
  const [sql, setSql] = useState("SELECT current_database(), current_user;");
  const [dbResult, setDbResult] = useState<Awaited<ReturnType<typeof api.queryDatabase>> | null>(null);
  const [schemaData, setSchemaData] = useState<Awaited<ReturnType<typeof api.databaseSchema>> | null>(null);
  const [writeConfirmed, setWriteConfirmed] = useState(false);
  const [httpRequest, setHttpRequest] = useState({ method: "GET", url: "https://", headers: "{}", body: "", confirmed: false });
  const [httpAuth, setHttpAuth] = useState({ type: "none", token: "", username: "", password: "", headerName: "X-API-Key" });
  const [httpResult, setHttpResult] = useState<Awaited<ReturnType<typeof api.apiPlaygroundRequest>> | null>(null);
  const [debuggerStatus, setDebuggerStatus] = useState<Awaited<ReturnType<typeof api.debuggerStatus>> | null>(null);
  const [debugState, setDebugState] = useState("stopped");
  const [debugThreadId, setDebugThreadId] = useState(1);
  const [debugOutput, setDebugOutput] = useState("");
  const [debugLines, setDebugLines] = useState("");
  const [debugFrames, setDebugFrames] = useState<Array<{ id: number; name: string; source?: { path?: string }; line: number }>>([]);
  const [debugVariables, setDebugVariables] = useState<Array<{ name: string; value: string; type?: string }>>([]);
  const debugSocket = useRef<WebSocket | null>(null);
  const debugSequence = useRef(1);
  const graphDrag = useRef<{ x: number; y: number; originX: number; originY: number } | null>(null);
  const [graphZoom, setGraphZoom] = useState(1);
  const [graphOffset, setGraphOffset] = useState({ x: 0, y: 0 });

  const loadTests = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { const value = await api.discoverTests(workspaceId); setTests(value); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not discover tests."); }
    finally { setBusy(false); }
  };
  const loadGraph = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { setGraph(await api.dependencyGraph(workspaceId)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not analyze dependencies."); }
    finally { setBusy(false); }
  };
  const loadPreview = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { const [detected, status] = await Promise.all([api.detectPreview(workspaceId), api.previewStatus(workspaceId)]); setPreviewDetected(detected); setPreview(status); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not inspect preview configuration."); }
    finally { setBusy(false); }
  };
  const loadConnections = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { const items = await api.databaseConnections(workspaceId); setConnections(items); if (!connectionId && items[0]) setConnectionId(items[0].id); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not load database connections."); }
    finally { setBusy(false); }
  };
  const loadDebugger = async () => { setBusy(true); setError(""); try { setDebuggerStatus(await api.debuggerStatus()); } catch (reason) { setError(reason instanceof Error ? reason.message : "Debugger status unavailable."); } finally { setBusy(false); } };
  useEffect(() => { if (tool === "tests") void loadTests(); else if (tool === "graph") void loadGraph(); else if (tool === "preview") void loadPreview(); else if (tool === "database") void loadConnections(); else if (tool === "debugger") void loadDebugger(); }, [tool, workspaceId]);
  useEffect(() => {
    if (tool !== "preview" || !workspaceId || preview?.status !== "running") return;
    const timer = window.setInterval(() => { void api.previewStatus(workspaceId).then(setPreview).catch(() => undefined); }, 2_000);
    return () => window.clearInterval(timer);
  }, [tool, workspaceId, preview?.status]);
  useEffect(() => {
    if (tool !== "graph" || !workspaceId) return;
    let refreshTimer = 0;
    let socket: WebSocket | null = null;
    let cancelled = false;
    void (async () => {
      const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin);
      const protocols = await websocketProtocols();
      if (cancelled) return;
      socket = new WebSocket(`${backend.replace(/^http/, "ws")}/api/v1/development/workspaces/${workspaceId}/watch`, protocols);
      socket.onmessage = (event) => {
        try { if (JSON.parse(event.data).type === "changes") { window.clearTimeout(refreshTimer); refreshTimer = window.setTimeout(() => void loadGraph(), 250); } } catch { /* Ignore malformed watcher events. */ }
      };
    })();
    return () => { cancelled = true; window.clearTimeout(refreshTimer); socket?.close(); };
  }, [tool, workspaceId]);
  useEffect(() => () => { debugSocket.current?.close(); }, []);

  const run = async (path?: string, testCase?: string) => {
    if (!workspaceId) return;
    setBusy(true); setError(""); setResult(null);
    try { setResult(await api.runTests(workspaceId, path, testCase)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Test run failed."); }
    finally { setBusy(false); }
  };

  const submitHttp = async () => {
    setBusy(true); setError(""); setHttpResult(null);
    try {
      const headers = JSON.parse(httpRequest.headers) as Record<string, string>;
      if (!headers || Array.isArray(headers) || typeof headers !== "object") throw new Error("Headers must be a JSON object.");
      if (!workspaceId) return;
      const requestHeaders = { ...headers };
      if (Object.keys(requestHeaders).some((name) => ["authorization", "proxy-authorization", "cookie", "x-api-key"].includes(name.toLowerCase()))) throw new Error("Use the masked Authentication fields for credentials.");
      if (httpAuth.type === "bearer" && httpAuth.token) requestHeaders.Authorization = `Bearer ${httpAuth.token}`;
      if (httpAuth.type === "basic") requestHeaders.Authorization = `Basic ${btoa(Array.from(new TextEncoder().encode(`${httpAuth.username}:${httpAuth.password}`), (byte) => String.fromCharCode(byte)).join(""))}`;
      if (httpAuth.type === "api-key" && httpAuth.token) requestHeaders[httpAuth.headerName] = httpAuth.token;
      setHttpResult(await api.apiPlaygroundRequest(workspaceId, { ...httpRequest, headers: requestHeaders }));
    } catch (reason) { setError(reason instanceof Error ? reason.message : "API request failed."); }
    finally { setBusy(false); }
  };
  const connectDb = async (event: FormEvent) => {
    event.preventDefault();
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { const connection = await api.connectDatabase(workspaceId, dbConfig); setConnections((items) => [...items, connection]); setConnectionId(connection.id); setDbConfig((value) => ({ ...value, password: "" })); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Database connection failed."); }
    finally { setBusy(false); }
  };
  const runSql = async () => {
    if (!workspaceId || !connectionId) return;
    setBusy(true); setError(""); setDbResult(null);
    try { setDbResult(await api.queryDatabase(workspaceId, connectionId, sql, writeConfirmed)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Database query failed."); }
    finally { setBusy(false); }
  };
  const loadSchema = async () => {
    if (!workspaceId || !connectionId) return;
    setBusy(true); setError("");
    try { setSchemaData(await api.databaseSchema(workspaceId, connectionId)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not load database schema."); }
    finally { setBusy(false); }
  };
  const restartPreview = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try { await api.stopPreview(workspaceId); setPreview(await api.startPreview(workspaceId)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Preview could not restart."); }
    finally { setBusy(false); }
  };
  const sendDebugRequest = (command: string, args: Record<string, unknown> = {}) => {
    const socket = debugSocket.current;
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ seq: debugSequence.current++, type: "request", command, arguments: args }));
  };
  const stopDebugger = () => { sendDebugRequest("disconnect", { terminateDebuggee: true, restart: false }); debugSocket.current?.close(); debugSocket.current = null; setDebugState("stopped"); };
  const restartDebugger = () => { stopDebugger(); window.setTimeout(() => void startDebugger(), 250); };
  const startDebugger = async () => {
    if (!workspaceId || !workspacePath || !activePath || !activePath.toLowerCase().endsWith(".py")) { setError("Open a Python file in the active workspace before starting the debugger."); return; }
    if (activeTab?.dirty) { setError("Save the active file before starting the debugger so the running code matches the editor."); return; }
    setBusy(true); setError(""); setDebugOutput(""); setDebugFrames([]); setDebugVariables([]);
    try {
      const status = await api.debuggerStatus(); setDebuggerStatus(status);
      if (!status.available) { setError(status.install ?? "Install debugpy to enable the Python debugger."); setBusy(false); return; }
      const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin);
      const socket = new WebSocket(`${backend.replace(/^http/, "ws")}/api/v1/development/workspaces/${workspaceId}/debugger`, await websocketProtocols());
      debugSocket.current = socket; debugSequence.current = 1; setDebugState("starting");
      socket.onopen = () => sendDebugRequest("initialize", { clientID: "mantis", adapterID: "debugpy", linesStartAt1: true, columnsStartAt1: true, pathFormat: "path", supportsVariableType: true, supportsConfigurationDoneRequest: true });
      socket.onmessage = (event) => {
        let message: Record<string, any>;
        try { message = JSON.parse(event.data) as Record<string, any>; } catch { setError("Debugger returned an invalid DAP message."); return; }
        if (message.type === "mantis_debugger_error") { setError(String(message.message ?? "Debugger adapter error.")); setDebugState("error"); return; }
        if (message.type === "response" && message.command === "initialize" && message.success) {
          const program = `${workspacePath.replace(/[\\/]+$/, "")}/${activePath.replace(/\\/g, "/")}`;
          sendDebugRequest("launch", { name: "Mantis Python Debug", type: "debugpy", request: "launch", program, cwd: workspacePath, console: "internalConsole", justMyCode: true });
        } else if (message.type === "event" && message.event === "initialized") {
          const lines = [...new Set(debugLines.split(/[ ,]+/).map(Number).filter((line) => Number.isInteger(line) && line > 0))];
          const sourcePath = `${workspacePath.replace(/[\\/]+$/, "")}/${activePath.replace(/\\/g, "/")}`;
          sendDebugRequest("setBreakpoints", { source: { name: activePath.split(/[\\/]/).pop(), path: sourcePath }, lines, breakpoints: lines.map((line) => ({ line })) });
          sendDebugRequest("configurationDone", {}); setDebugState("running"); setBusy(false);
        } else if (message.type === "event" && message.event === "output") setDebugOutput((value) => `${value}${String(message.body?.output ?? "")}`.slice(-20_000));
        else if (message.type === "event" && message.event === "stopped") { setDebugState("paused"); setDebugThreadId(message.body?.threadId ?? 1); sendDebugRequest("stackTrace", { threadId: message.body?.threadId, startFrame: 0, levels: 30 }); }
        else if (message.type === "event" && message.event === "continued") setDebugState("running");
        else if (message.type === "event" && message.event === "terminated") { setDebugState("stopped"); socket.close(); }
        else if (message.type === "response" && message.command === "stackTrace") {
          const frames = message.body?.stackFrames ?? []; setDebugFrames(frames);
          if (frames[0]?.id) sendDebugRequest("scopes", { frameId: frames[0].id });
          const frame = frames[0];
          if (frame?.source?.path) { const relative = frame.source.path.replace(/\\/g, "/").replace(`${workspacePath.replace(/\\/g, "/")}/`, ""); if (!relative.startsWith("../") && relative !== frame.source.path) window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: relative, line: frame.line } })); }
        } else if (message.type === "response" && message.command === "scopes") {
          const reference = message.body?.scopes?.[0]?.variablesReference;
          if (reference) sendDebugRequest("variables", { variablesReference: reference }); else setDebugVariables([]);
        } else if (message.type === "response" && message.command === "variables") setDebugVariables(message.body?.variables ?? []);
        else if (message.type === "response" && message.success === false) setError(String(message.message ?? `${message.command} failed.`));
      };
      socket.onerror = () => { setError("Debugger connection failed."); setDebugState("error"); setBusy(false); };
      socket.onclose = () => { if (debugState !== "error") setDebugState("stopped"); setBusy(false); };
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not start debugger."); setDebugState("error"); setBusy(false); }
  };

  const visibleNodes = useMemo(() => (graph?.nodes ?? []).filter((node) => !filter || node.id.toLowerCase().includes(filter.toLowerCase())).slice(0, 120), [graph, filter]);
  const nodePosition = new Map(visibleNodes.map((node, index) => [node.id, { x: 70 + (index % 6) * 160, y: 48 + Math.floor(index / 6) * 80 }]));
  const visibleEdges = (graph?.edges ?? []).filter((edge) => nodePosition.has(edge.source) && nodePosition.has(edge.target)).slice(0, 350);

  return <section className="developer-tools-panel">
    <header className="panel-heading"><strong><Activity size={15} /> Developer Tools</strong><button onClick={() => tool === "tests" ? void loadTests() : tool === "graph" ? void loadGraph() : tool === "preview" ? void loadPreview() : tool === "database" ? void loadConnections() : tool === "debugger" ? void loadDebugger() : setHttpResult(null)} disabled={busy} title="Refresh"><RefreshCw size={14} /></button></header>
    <nav className="developer-tool-tabs"><button className={tool === "tests" ? "active" : ""} onClick={() => setTool("tests")}>Test Explorer</button><button className={tool === "graph" ? "active" : ""} onClick={() => setTool("graph")}>Dependency Graph</button><button className={tool === "preview" ? "active" : ""} onClick={() => setTool("preview")}>Live Preview</button><button className={tool === "api" ? "active" : ""} onClick={() => setTool("api")}>API</button><button className={tool === "database" ? "active" : ""} onClick={() => setTool("database")}>Database</button><button className={tool === "debugger" ? "active" : ""} onClick={() => setTool("debugger")}>Debugger</button></nav>
    {!workspaceId ? <div className="empty-panel">Open a project to use developer tools.</div> : tool === "tests" ? <div className="developer-tool-body">
      <div className="developer-tool-toolbar"><span>{tests?.framework ?? "Detecting framework…"}{tests && !tests.runner_available ? " · runner unavailable" : ""}</span><button onClick={() => void run()} disabled={busy || !tests?.runner_available}><Play size={13} />Run All</button></div>
      {tests?.message && <p className="developer-tool-note">{tests.message}</p>}
      {(tests?.files ?? []).map((file) => <article className="test-file" key={file.path}>
        <div><button className="tool-link" onClick={() => { setSelectedFile(file.path); setSelectedCase(""); }}>{file.path}</button><button onClick={() => void run(file.path)} disabled={busy || !tests?.runner_available} title="Run test file"><Play size={12} /></button></div>
        {file.cases.map((name) => <button className={`test-case ${selectedFile === file.path && selectedCase === name ? "selected" : ""}`} key={name} onClick={() => { setSelectedFile(file.path); setSelectedCase(name); }} onDoubleClick={() => void run(file.path, name)}>{name}<span>Double click to run</span></button>)}
      </article>)}
      {!tests?.files.length && tests && <div className="empty-panel">No test files found for this project.</div>}
      {selectedFile && <div className="developer-tool-toolbar"><span>{selectedCase || selectedFile}</span><button onClick={() => void run(selectedFile, selectedCase || undefined)} disabled={busy}><Play size={13} />Run Selected</button></div>}
      {result && <div className={`tool-result ${result.status}`}><strong>{result.status} · {result.duration_ms} ms</strong>{result.status !== "passed" && <button onClick={() => void run(result.path ?? undefined, result.case ?? undefined)} disabled={busy}>Rerun Failed</button>}<pre>{result.output || "No output"}</pre></div>}
    </div> : tool === "graph" ? <div className="developer-tool-body">
      <div className="developer-tool-toolbar"><span>{graph ? `${graph.nodes.length} files · ${graph.edges.length} imports${graph.cycles.length ? ` · ${graph.cycles.length} circular groups` : ""}` : "Dependency analysis"}</span><input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filter files" /></div>
      {graph?.truncated && <p className="developer-tool-note">Showing a bounded graph for this large workspace.</p>}
      {graph && <svg className="dependency-graph" viewBox={`0 0 1040 ${Math.max(240, Math.ceil(visibleNodes.length / 6) * 80 + 50)}`} role="img" aria-label="Project dependency graph" onWheel={(event) => { event.preventDefault(); setGraphZoom((value) => Math.max(.5, Math.min(2.5, value * (event.deltaY < 0 ? 1.1 : .9)))); }} onPointerDown={(event) => { if ((event.target as HTMLElement).closest("g")) return; graphDrag.current = { x: event.clientX, y: event.clientY, originX: graphOffset.x, originY: graphOffset.y }; event.currentTarget.setPointerCapture(event.pointerId); }} onPointerMove={(event) => { const drag = graphDrag.current; if (drag) setGraphOffset({ x: drag.originX + event.clientX - drag.x, y: drag.originY + event.clientY - drag.y }); }} onPointerUp={() => { graphDrag.current = null; }}>
        <g transform={`translate(${graphOffset.x} ${graphOffset.y}) scale(${graphZoom})`}>
        {visibleEdges.map((edge) => { const from = nodePosition.get(edge.source)!; const to = nodePosition.get(edge.target)!; return <line key={`${edge.source}:${edge.target}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} />; })}
        {visibleNodes.map((node) => { const point = nodePosition.get(node.id)!; return <g key={node.id} transform={`translate(${point.x},${point.y})`} role="button" tabIndex={0} onClick={() => window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: node.id } }))} onKeyDown={(event) => event.key === "Enter" && window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: node.id } }))}><rect x="-66" y="-17" width="132" height="34" rx="5" /><text textAnchor="middle" y="4">{node.label.length > 18 ? `${node.label.slice(0, 16)}…` : node.label}</text><title>{node.id}</title></g>; })}
        </g>
      </svg>}
      {graph?.cycles.map((cycle, index) => <p className="developer-tool-note" key={index}>Circular import: {cycle.join(" → ")}</p>)}
    </div> : tool === "preview" ? <div className="developer-tool-body">
      <div className="developer-tool-toolbar"><span>{previewDetected?.framework ?? "Detecting framework…"} · {preview?.status ?? "stopped"}</span><div><button onClick={() => void (preview?.status === "running" ? api.stopPreview(workspaceId).then(setPreview) : api.startPreview(workspaceId).then(setPreview)).catch((reason) => setError(reason instanceof Error ? reason.message : "Preview could not start."))} disabled={busy || (!preview?.url && !previewDetected?.available)}>{preview?.status === "running" ? "Stop" : "Start Preview"}</button>{preview?.status === "running" && <button onClick={() => void restartPreview()} disabled={busy}>Restart</button>}{preview?.url && <button onClick={() => window.open(preview.url!, "_blank", "noopener,noreferrer")}>Open externally</button>}</div></div>
      {previewDetected?.reason && <p className="developer-tool-note">{previewDetected.reason}</p>}
      {hasUnsavedChanges && <p className="developer-tool-note">Save editor changes before refreshing the running preview.</p>}
      {preview?.url && <iframe className="preview-frame" src={preview.url} title="Workspace live preview" sandbox="allow-scripts allow-forms allow-same-origin" referrerPolicy="no-referrer" />}
      {preview?.logs?.length ? <pre className="preview-logs">{preview.logs.join("\n")}</pre> : <div className="empty-panel">Start the detected project script to see its logs and application.</div>}
    </div> : tool === "api" ? <div className="developer-tool-body">
      <label className="tool-field">Method<select value={httpRequest.method} onChange={(event) => setHttpRequest((value) => ({ ...value, method: event.target.value, confirmed: false }))}>{["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"].map((method) => <option key={method}>{method}</option>)}</select></label>
      <label className="tool-field">URL<input value={httpRequest.url} onChange={(event) => setHttpRequest((value) => ({ ...value, url: event.target.value }))} placeholder="https://api.example.com/resource" /></label>
      <label className="tool-field">Authentication<select value={httpAuth.type} onChange={(event) => setHttpAuth((value) => ({ ...value, type: event.target.value }))}><option value="none">None</option><option value="bearer">Bearer token</option><option value="basic">Basic authentication</option><option value="api-key">API key header</option></select></label>
      {httpAuth.type === "bearer" && <label className="tool-field">Bearer token<input type="password" autoComplete="off" value={httpAuth.token} onChange={(event) => setHttpAuth((value) => ({ ...value, token: event.target.value }))} /></label>}
      {httpAuth.type === "api-key" && <><label className="tool-field">API key header name<input value={httpAuth.headerName} onChange={(event) => setHttpAuth((value) => ({ ...value, headerName: event.target.value }))} /></label><label className="tool-field">API key<input type="password" autoComplete="off" value={httpAuth.token} onChange={(event) => setHttpAuth((value) => ({ ...value, token: event.target.value }))} /></label></>}
      {httpAuth.type === "basic" && <><label className="tool-field">Username<input autoComplete="username" value={httpAuth.username} onChange={(event) => setHttpAuth((value) => ({ ...value, username: event.target.value }))} /></label><label className="tool-field">Password<input type="password" autoComplete="new-password" value={httpAuth.password} onChange={(event) => setHttpAuth((value) => ({ ...value, password: event.target.value }))} /></label></>}
      <label className="tool-field">Additional headers (JSON)<textarea value={httpRequest.headers} onChange={(event) => setHttpRequest((value) => ({ ...value, headers: event.target.value }))} rows={4} /></label>
      <label className="tool-field">Request body<textarea value={httpRequest.body} onChange={(event) => setHttpRequest((value) => ({ ...value, body: event.target.value }))} rows={5} /></label>
      {["POST", "PUT", "PATCH", "DELETE"].includes(httpRequest.method) && <label className="tool-confirm"><input type="checkbox" checked={httpRequest.confirmed} onChange={(event) => setHttpRequest((value) => ({ ...value, confirmed: event.target.checked }))} />Confirm sending a data-modifying request</label>}
      <button className="tool-primary" onClick={() => void submitHttp()} disabled={busy || (["POST", "PUT", "PATCH", "DELETE"].includes(httpRequest.method) && !httpRequest.confirmed)}><Play size={13} />Send Request</button>
      {httpResult && <div className="tool-result"><strong>{httpResult.status} {httpResult.reason} · {httpResult.duration_ms} ms</strong><details><summary>Response headers</summary><pre>{JSON.stringify(httpResult.headers, null, 2)}</pre></details><pre>{formatResponse(httpResult.body)}</pre></div>}
      <p className="developer-tool-note">Requests to localhost and private network addresses are blocked to reduce SSRF risk. Redirects are not followed.</p>
    </div> : tool === "debugger" ? <div className="developer-tool-body">
      <div className="developer-tool-toolbar"><span>{debuggerStatus?.adapter ?? "Checking Python debugger…"} · {debugState}</span>{debugState === "stopped" || debugState === "error" ? <button onClick={() => void startDebugger()} disabled={busy || !debuggerStatus?.available}><Play size={13} />Start</button> : <><button onClick={restartDebugger}>Restart</button><button onClick={stopDebugger}>Stop</button></>}</div>
      {!debuggerStatus?.available && <p className="developer-tool-note">Install the real debugpy DAP adapter to enable Python debugging. {debuggerStatus?.install ?? "Checking adapter availability…"}</p>}
      <p className="developer-tool-note">Target: {activePath || "No active file"}. Set breakpoint line numbers separated by commas before starting.</p>
      <label className="tool-field">Breakpoint lines<input value={debugLines} onChange={(event) => setDebugLines(event.target.value)} placeholder="12, 24" /></label>
      <div className="debug-controls"><button onClick={() => sendDebugRequest("continue", { threadId: debugThreadId })} disabled={debugState !== "paused"}>Continue</button><button onClick={() => sendDebugRequest("pause", { threadId: debugThreadId })} disabled={debugState !== "running"}>Pause</button><button onClick={() => sendDebugRequest("next", { threadId: debugThreadId })} disabled={debugState !== "paused"}>Step Over</button><button onClick={() => sendDebugRequest("stepIn", { threadId: debugThreadId })} disabled={debugState !== "paused"}>Step Into</button><button onClick={() => sendDebugRequest("stepOut", { threadId: debugThreadId })} disabled={debugState !== "paused"}>Step Out</button></div>
      <h4>Call stack</h4>{debugFrames.map((frame) => <button className="tool-link debug-frame" key={frame.id} onClick={() => frame.source?.path && window.dispatchEvent(new CustomEvent("mantis:open-file", { detail: { path: frame.source.path.replace(/\\/g, "/").replace(`${workspacePath?.replace(/\\/g, "/")}/`, ""), line: frame.line } }))}>{frame.name} · {frame.source?.path}:{frame.line}</button>)}
      <h4>Local variables</h4><pre className="preview-logs">{debugVariables.map((item) => `${item.name}: ${item.value}${item.type ? ` (${item.type})` : ""}`).join("\n") || "Variables appear when execution pauses."}</pre>
      <h4>Debug output</h4><pre className="preview-logs">{debugOutput || "No debug output yet."}</pre>
    </div> : <div className="developer-tool-body">
      <form className="db-connect-form" onSubmit={(event) => void connectDb(event)}><strong>PostgreSQL connection</strong><input aria-label="Connection name" placeholder="Connection name" value={dbConfig.name} onChange={(event) => setDbConfig((value) => ({ ...value, name: event.target.value }))} /><input aria-label="Host" placeholder="Host" value={dbConfig.host} onChange={(event) => setDbConfig((value) => ({ ...value, host: event.target.value }))} /><input aria-label="Port" type="number" value={dbConfig.port} onChange={(event) => setDbConfig((value) => ({ ...value, port: Number(event.target.value) }))} /><input aria-label="Database" placeholder="Database" value={dbConfig.database} onChange={(event) => setDbConfig((value) => ({ ...value, database: event.target.value }))} /><input aria-label="Username" placeholder="Username" value={dbConfig.username} onChange={(event) => setDbConfig((value) => ({ ...value, username: event.target.value }))} /><input aria-label="Password" type="password" placeholder="Password" value={dbConfig.password} onChange={(event) => setDbConfig((value) => ({ ...value, password: event.target.value }))} /><label className="tool-confirm"><input type="checkbox" checked={dbConfig.read_only} onChange={(event) => setDbConfig((value) => ({ ...value, read_only: event.target.checked }))} />Read-only connection</label><button disabled={busy || !dbConfig.password}>Connect</button></form>
      {connections.length > 0 && <div className="developer-tool-toolbar"><select value={connectionId} onChange={(event) => setConnectionId(event.target.value)}>{connections.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.host}/{item.database}{item.read_only ? " · read-only" : ""}</option>)}</select><button onClick={() => void loadSchema()} disabled={busy}>Refresh Schema</button><button onClick={() => { if (workspaceId && connectionId) void api.disconnectDatabase(workspaceId, connectionId).then(() => { setConnections((items) => items.filter((item) => item.id !== connectionId)); setConnectionId(""); setSchemaData(null); }); }}>Disconnect</button></div>}
      {schemaData && <details className="db-schema"><summary>Database schema · {schemaData.rows.length} columns</summary><pre>{schemaData.rows.map((row) => `${row[0]}.${row[1]} · ${row[2]} (${row[3]})`).join("\n")}</pre></details>}
      <label className="tool-field">SQL<textarea className="sql-editor" value={sql} onChange={(event) => setSql(event.target.value)} rows={8} spellCheck={false} /></label>
      <label className="tool-confirm"><input type="checkbox" checked={writeConfirmed} onChange={(event) => setWriteConfirmed(event.target.checked)} />Confirm data-modifying SQL</label><button className="tool-primary" onClick={() => void runSql()} disabled={busy || !connectionId}><Play size={13} />Run Query</button>
      {!connections.length && <p className="developer-tool-note">Database credentials stay in backend memory for this running session and are isolated by workspace. Install the optional psycopg dependency to connect PostgreSQL.</p>}
      {dbResult && <><div className="developer-tool-toolbar"><span>{dbResult.affected_rows} affected · {dbResult.duration_ms} ms{dbResult.truncated ? " · first 500 rows shown" : ""}</span><button onClick={() => downloadCsv(dbResult.columns, dbResult.rows)}>Export CSV</button></div><div className="db-results"><table><thead><tr>{dbResult.columns.map((column) => <th key={column}>{column}</th>)}</tr></thead><tbody>{dbResult.rows.map((row, index) => <tr key={index}>{row.map((value, cell) => <td key={cell}>{String(value ?? "NULL")}</td>)}</tr>)}</tbody></table></div></>}
    </div>}
    {busy && <p className="developer-tool-note" role="status">Working…</p>}{error && <p className="error-text">{error}</p>}
  </section>;
}

function formatResponse(value: string): string {
  try { return JSON.stringify(JSON.parse(value), null, 2); } catch { return value; }
}

function downloadCsv(columns: string[], rows: unknown[][]): void {
  const escape = (value: unknown) => `"${String(value ?? "").replace(/"/g, '""')}"`;
  const csv = [columns, ...rows].map((row) => row.map(escape).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const anchor = document.createElement("a"); anchor.href = url; anchor.download = "mantis-query-results.csv"; anchor.click(); URL.revokeObjectURL(url);
}
