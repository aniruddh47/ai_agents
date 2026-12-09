import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { ChevronDown, ChevronUp, FilePlus2, Maximize2, Minimize2, Search, SquareTerminal, Split, Square, X } from "lucide-react";
import "@xterm/xterm/css/xterm.css";
import { api, websocketProtocols } from "../services/api";
import { terminalSocketUrl, type TerminalShell } from "./terminalTabs";
import { mantisTerminalTheme } from "../theme/xterm";

interface TerminalTab { id: string; name: string; shell: TerminalShell; }

function TerminalView({ tab, workspaceId, terminalFontSize, reconnectKey, onReady, onCommand, onStatus }: {
  tab: TerminalTab;
  workspaceId: string;
  terminalFontSize: number;
  reconnectKey: number;
  onReady: (id: string, terminal: Terminal, socket: WebSocket) => void;
  onCommand: () => void;
  onStatus: (id: string, message: string | null) => void;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const terminalRef = useRef<Terminal | null>(null);
  useEffect(() => {
    if (!hostRef.current) return;
    const terminal = new Terminal({ theme: mantisTerminalTheme, fontSize: terminalFontSize, convertEol: true, scrollback: 10_000 });
    terminalRef.current = terminal;
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(hostRef.current);
    let socket: WebSocket | null = null;
    let disposed = false;
    let pendingInput = "";
    let connectionErrorReported = false;
    const report = (message: string) => { terminal.writeln(`\r\n\x1b[31m${message}\x1b[0m`); onStatus(tab.id, message); };
    const reportConnection = (message: string) => { if (connectionErrorReported) return; connectionErrorReported = true; report(message); };
    const resize = () => {
      if (!hostRef.current || hostRef.current.clientWidth === 0 || hostRef.current.clientHeight === 0) return;
      try { fit.fit(); } catch { return; }
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "resize", cols: terminal.cols, rows: terminal.rows }));
    };
    const observer = new ResizeObserver(resize);
    observer.observe(hostRef.current);
    terminal.onData((data) => {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "input", data }));
      else pendingInput += data;
      if (data.includes("\r") || data.includes("\n")) onCommand();
    });
    void websocketProtocols().then((protocols) => {
      if (disposed) return;
      socket = new WebSocket(terminalSocketUrl(workspaceId, tab.shell), protocols);
      socket.onopen = () => { connectionErrorReported = false; onStatus(tab.id, null); terminal.writeln("\r\nMantis terminal connected.\r\n"); resize(); if (pendingInput) { socket?.send(JSON.stringify({ type: "input", data: pendingInput })); pendingInput = ""; } terminal.focus(); };
      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data) as { type: string; data?: string };
          if (message.type === "output" && message.data) { terminal.write(message.data); onCommand(); }
          else if (message.type === "error" && message.data) report(message.data.replace(/\x1b/g, ""));
        } catch { report("[terminal message error]"); }
      };
      socket.onerror = () => { if (!disposed) reportConnection("[terminal WebSocket error]"); };
      socket.onclose = (event) => {
        if (disposed) return;
        const reason = event.code === 1008 ? "[terminal connection rejected: authentication or workspace access]" : `[terminal connection closed${event.reason ? `: ${event.reason}` : ""}]`;
        reportConnection(reason);
      };
      onReady(tab.id, terminal, socket);
      requestAnimationFrame(resize);
    }).catch((reason: unknown) => report(reason instanceof Error ? `[terminal authentication failed: ${reason.message}]` : "[terminal authentication failed]"));
    return () => { disposed = true; observer.disconnect(); socket?.close(); terminal.dispose(); terminalRef.current = null; };
  }, [tab.id, tab.shell, workspaceId, terminalFontSize, reconnectKey]);
  return <div ref={hostRef} className="terminal-host" onMouseDown={() => terminalRef.current?.focus()} onClick={() => terminalRef.current?.focus()} />;
}

const DEFAULT_TERMINAL_HEIGHT = 240;
const MIN_TERMINAL_HEIGHT = 190;

export function TerminalTabsPanel({ workspaceId, selection = "", onCommandComplete, terminalFontSize = 12, output = "", isRunning = false, onStop = () => undefined }: {
  workspaceId: string | null;
  selection?: string;
  onCommandComplete: () => void;
  terminalFontSize?: number;
  output?: string;
  isRunning?: boolean;
  onStop?: () => void;
}) {
  const [tabs, setTabs] = useState<TerminalTab[]>([{ id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" }]);
  const [activeId, setActiveId] = useState<string | null>(() => tabs[0]?.id ?? null);
  const [split, setSplit] = useState(false);
  const [search, setSearch] = useState("");
  const [outputOpen, setOutputOpen] = useState(false);
  const [maximized, setMaximized] = useState(false);
  const [terminalHeight, setTerminalHeight] = useState(DEFAULT_TERMINAL_HEIGHT);
  const [previousHeight, setPreviousHeight] = useState(DEFAULT_TERMINAL_HEIGHT);
  const [reconnects, setReconnects] = useState<Record<string, number>>({});
  const [connectionErrors, setConnectionErrors] = useState<Record<string, string>>({});
  const terminals = useRef(new Map<string, Terminal>());
  const sockets = useRef(new Map<string, WebSocket>());
  const active = tabs.find((tab) => tab.id === activeId) ?? tabs[0];
  const hasOutput = Boolean(output && output !== "Run a Python or JavaScript file to see output here.");

  useEffect(() => { if (!activeId && tabs[0]) setActiveId(tabs[0].id); }, [activeId, tabs]);
  useEffect(() => {
    const stored = workspaceId ? Number.parseInt(localStorage.getItem(`mantis-terminal-height:${workspaceId}`) ?? "", 10) : NaN;
    setTerminalHeight(Number.isFinite(stored) ? Math.max(MIN_TERMINAL_HEIGHT, stored) : DEFAULT_TERMINAL_HEIGHT);
  }, [workspaceId]);
  useEffect(() => { document.documentElement.style.setProperty("--mantis-terminal-height", `${terminalHeight}px`); }, [terminalHeight]);
  useEffect(() => { if (hasOutput) setOutputOpen(true); }, [hasOutput]);
  useEffect(() => {
    const focus = () => { if (active) terminals.current.get(active.id)?.focus(); };
    window.addEventListener("mantis:focus-terminal", focus);
    return () => window.removeEventListener("mantis:focus-terminal", focus);
  }, [active]);
  const setConnectionError = (id: string, message: string | null) => setConnectionErrors((current) => { const next = { ...current }; if (message) next[id] = message; else delete next[id]; return next; });
  const add = () => { const shell = (window.prompt("Shell (powershell, cmd, git-bash, wsl)", "powershell")?.trim().toLowerCase() || "powershell") as TerminalShell; const tab = { id: crypto.randomUUID(), name: shell, shell }; setTabs((items) => [...items, tab]); setActiveId(tab.id); };
  const close = (id: string) => { sockets.current.get(id)?.close(); sockets.current.delete(id); terminals.current.get(id)?.dispose(); terminals.current.delete(id); setConnectionErrors((current) => { const next = { ...current }; delete next[id]; return next; }); setTabs((items) => { const next = items.filter((tab) => tab.id !== id); if (!next.length) { const replacement = { id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" as TerminalShell }; setActiveId(replacement.id); return [replacement]; } if (id === activeId) setActiveId(next[0].id); return next; }); };
  const rename = (tab: TerminalTab) => { const name = window.prompt("Terminal name", tab.name)?.trim(); if (name) setTabs((items) => items.map((item) => item.id === tab.id ? { ...item, name } : item)); };
  const find = () => { const terminal = active && terminals.current.get(active.id); if (!terminal || !search) return; const buffer = terminal.buffer.active; for (let line = 0; line < buffer.length; line += 1) { if (buffer.getLine(line)?.translateToString().includes(search)) { terminal.scrollToLine(line); terminal.selectLines(line, line); break; } } };
  const runSelected = () => { if (!selection || !active) return; const socket = sockets.current.get(active.id); if (socket?.readyState === WebSocket.OPEN) { socket.send(JSON.stringify({ type: "input", data: selection + "\r" })); onCommandComplete(); } };
  const runTask = async () => { if (!workspaceId || !active) return; const tasks = await api.listTasks(workspaceId); if (!tasks.length) { window.alert("No configured tasks were found."); return; } const answer = window.prompt(`Run task:\n${tasks.map((task, index) => `${index + 1}. ${task.label}`).join("\n")}`, "1"); const index = Number.parseInt(answer ?? "", 10) - 1; const task = tasks[index]; if (!task) return; const terminal = terminals.current.get(active.id); if (!terminal) return; const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin); const socket = new WebSocket(backend.replace(/^http/, "ws") + `/api/v1/development/workspaces/${workspaceId}/tasks/run`, await websocketProtocols()); socket.onopen = () => socket.send(JSON.stringify({ task: task.label })); socket.onmessage = (event) => { const message = JSON.parse(event.data) as { type: string; channel?: string; data?: string; status?: string; exit_code?: number | null }; if (message.type === "output") terminal.write(message.channel === "stderr" ? `\x1b[31m${message.data ?? ""}\x1b[0m` : message.data ?? ""); if (message.type === "exit") { terminal.writeln(`\r\n[task ${message.status}] exit code ${message.exit_code ?? "none"}`); onCommandComplete(); socket.close(); } }; socket.onerror = () => terminal.writeln("\r\n\x1b[31m[task failed to connect]\x1b[0m"); };
  const startResize = (event: ReactPointerEvent<HTMLDivElement>) => { event.preventDefault(); const startY = event.clientY; const startHeight = terminalHeight; const move = (next: PointerEvent) => updateHeight(startHeight - (next.clientY - startY)); const stop = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", stop); }; window.addEventListener("pointermove", move); window.addEventListener("pointerup", stop); };
  const toggleMaximize = () => { if (maximized) { updateHeight(previousHeight); setMaximized(false); } else { setPreviousHeight(terminalHeight); updateHeight(Math.max(MIN_TERMINAL_HEIGHT, window.innerHeight - 110)); setMaximized(true); } };
  const activeError = active ? connectionErrors[active.id] : undefined;
  const updateHeight = (height: number) => { const next = Math.max(MIN_TERMINAL_HEIGHT, Math.min(Math.round(window.innerHeight * 0.8), Math.round(height))); setTerminalHeight(next); if (workspaceId) localStorage.setItem(`mantis-terminal-height:${workspaceId}`, String(next)); };

  return <section className="terminal-panel" style={{ "--terminal-height": `${terminalHeight}px` } as CSSProperties}><div className="terminal-resize-handle" onPointerDown={startResize} title="Drag to resize terminal" /><div className="terminal-heading"><span><SquareTerminal size={14} />Terminal</span><div className="terminal-actions">{activeError && <><span className="terminal-error-label" title={activeError}>{activeError}</span><button onClick={() => { setConnectionError(active?.id ?? "", null); if (active) setReconnects((current) => ({ ...current, [active.id]: (current[active.id] ?? 0) + 1 })); }} title="Reconnect terminal">Reconnect</button></>}<input value={search} onChange={(event) => setSearch(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); find(); } }} placeholder="Find in terminal" aria-label="Find in terminal" /><button onClick={find} title="Search terminal"><Search size={14} /></button><button onClick={runSelected} disabled={!selection || !activeId} title="Run selected text in terminal">Run selected</button><button onClick={() => void runTask()} disabled={!workspaceId} title="Run Task">Tasks</button><button onClick={() => setSplit((value) => !value)} title="Split terminal"><Split size={14} /></button><button onClick={add} title="New terminal"><FilePlus2 size={14} /></button><button onClick={() => setOutputOpen((value) => !value)} title={outputOpen ? "Hide output" : "Show output"}>{outputOpen ? <ChevronDown size={14} /> : <ChevronUp size={14} />} Output</button><button onClick={toggleMaximize} title={maximized ? "Restore terminal size" : "Maximize terminal"}>{maximized ? <Minimize2 size={14} /> : <Maximize2 size={14} />}</button></div></div>{outputOpen && <div className="output-panel"><div className="output-heading"><span>Output</span><span className="output-channels">Run · Agent · Git · Language Server · Tasks</span>{isRunning && <button onClick={onStop} title="Stop running task"><Square size={12} />Stop</button>}</div><pre>{output}</pre></div>}<div className="terminal-tabs">{tabs.map((tab) => <button key={tab.id} className={tab.id === activeId ? "active" : ""} onClick={() => setActiveId(tab.id)} onDoubleClick={() => rename(tab)}>{tab.name}<span onClick={(event) => { event.stopPropagation(); close(tab.id); }}><X size={11} /></span></button>)}</div><div className={`terminal-views ${split ? "split" : ""}`}>{workspaceId ? tabs.map((tab, index) => <div className="terminal-view-slot" key={tab.id} style={{ display: split ? (index < 2 ? "block" : "none") : tab.id === activeId ? "block" : "none" }}><TerminalView tab={tab} workspaceId={workspaceId} terminalFontSize={terminalFontSize} reconnectKey={reconnects[tab.id] ?? 0} onReady={(id, terminal, socket) => { terminals.current.set(id, terminal); sockets.current.set(id, socket); }} onCommand={onCommandComplete} onStatus={setConnectionError} /></div>) : <div className="terminal-empty">Open a workspace to start a terminal.</div>}</div></section>;
}
