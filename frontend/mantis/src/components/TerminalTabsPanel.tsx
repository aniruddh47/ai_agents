import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { ChevronDown, Maximize2, Minimize2, MoreHorizontal, Plus, Search, Settings2, SquareTerminal, Split, Trash2, X } from "lucide-react";
import "@xterm/xterm/css/xterm.css";
import { api, websocketProtocols } from "../services/api";
import { reorderTerminalTabs, terminalRunCommand, terminalSocketUrl, type TerminalShell, type TerminalTabState } from "./terminalTabs";
import { mantisTerminalTheme } from "../theme/xterm";
import { AGENT_NAME } from "../brand";

type TerminalTab = TerminalTabState;
type BottomView = "problems" | "output" | "terminal";

function TerminalView({ tab, workspaceId, terminalFontSize, reconnectKey, onReady, onCommand, onStatus, onFind }: {
  tab: TerminalTab;
  workspaceId: string;
  terminalFontSize: number;
  reconnectKey: number;
  onReady: (id: string, terminal: Terminal, socket: WebSocket) => void;
  onCommand: () => void;
  onStatus: (id: string, message: string | null) => void;
  onFind: () => void;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const terminalRef = useRef<Terminal | null>(null);
  useEffect(() => {
    if (!hostRef.current) return;
    const terminal = new Terminal({ theme: mantisTerminalTheme, fontSize: terminalFontSize, convertEol: true, scrollback: 10_000, cursorBlink: true });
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
    terminal.attachCustomKeyEventHandler((event) => {
      if (event.type === "keydown" && event.ctrlKey && event.key.toLowerCase() === "f") { event.preventDefault(); onFind(); return false; }
      return true;
    });
    terminal.onData((data) => {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "input", data }));
      else pendingInput += data;
      if (data.includes("\r") || data.includes("\n")) onCommand();
    });
    void websocketProtocols().then((protocols) => {
      if (disposed) return;
      socket = new WebSocket(terminalSocketUrl(workspaceId, tab.shell), protocols);
      socket.onopen = () => { connectionErrorReported = false; onStatus(tab.id, null); terminal.writeln(`\r\n${AGENT_NAME} terminal connected.\r\n`); resize(); if (pendingInput) { socket?.send(JSON.stringify({ type: "input", data: pendingInput })); pendingInput = ""; } terminal.focus(); };
      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data) as { type: string; data?: string };
          if (message.type === "output" && message.data) { terminal.write(message.data); onCommand(); }
          else if (message.type === "error" && message.data) report(message.data.replace(/\x1b/g, ""));
        } catch { report("[terminal message error]"); }
      };
      socket.onerror = () => { if (!disposed) reportConnection("[terminal WebSocket error]"); };
      socket.onclose = (event) => { if (disposed) return; reportConnection(event.code === 1008 ? "[terminal connection rejected: authentication or workspace access]" : `[terminal connection closed${event.reason ? `: ${event.reason}` : ""}]`); };
      onReady(tab.id, terminal, socket);
      requestAnimationFrame(resize);
    }).catch((reason: unknown) => report(reason instanceof Error ? `[terminal authentication failed: ${reason.message}]` : "[terminal authentication failed]"));
    return () => { disposed = true; observer.disconnect(); socket?.close(); terminal.dispose(); terminalRef.current = null; };
  }, [tab.id, tab.shell, workspaceId, terminalFontSize, reconnectKey]);
  return <div ref={hostRef} className="terminal-host" onMouseDown={() => terminalRef.current?.focus()} onClick={() => terminalRef.current?.focus()} />;
}

const DEFAULT_TERMINAL_HEIGHT = 240;
const MIN_TERMINAL_HEIGHT = 190;
const shells: Array<{ id: TerminalShell; label: string }> = [
  { id: "powershell", label: "PowerShell" },
  { id: "cmd", label: "Command Prompt" },
  { id: "git-bash", label: "Git Bash" },
  { id: "wsl", label: "WSL" },
];

export function TerminalTabsPanel({ workspaceId, onCommandComplete, terminalFontSize = 12, output = "", isRunning = false, onStop = () => undefined }: {
  workspaceId: string | null;
  selection?: string;
  onCommandComplete: () => void;
  terminalFontSize?: number;
  output?: string;
  isRunning?: boolean;
  onStop?: () => void;
}) {
  const defaultTab = () => ({ id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" as TerminalShell });
  const [tabs, setTabs] = useState<TerminalTab[]>([defaultTab()]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [activeView, setActiveView] = useState<BottomView>("terminal");
  const [shellMenuOpen, setShellMenuOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [findOpen, setFindOpen] = useState(false);
  const [findText, setFindText] = useState("");
  const [findMatch, setFindMatch] = useState(0);
  const [runInput, setRunInput] = useState("");
  const [split, setSplit] = useState(false);
  const [maximized, setMaximized] = useState(false);
  const [terminalHeight, setTerminalHeight] = useState(DEFAULT_TERMINAL_HEIGHT);
  const [previousHeight, setPreviousHeight] = useState(DEFAULT_TERMINAL_HEIGHT);
  const [reconnects, setReconnects] = useState<Record<string, number>>({});
  const [connectionErrors, setConnectionErrors] = useState<Record<string, string>>({});
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const terminals = useRef(new Map<string, Terminal>());
  const sockets = useRef(new Map<string, WebSocket>());
  const [loadedWorkspace, setLoadedWorkspace] = useState<string | null | undefined>(undefined);
  const active = tabs.find((tab) => tab.id === activeId) ?? tabs[0];
  const hasOutput = Boolean(output && output !== "Run a Python or JavaScript file to see output here.");
  const problemCount = 0;
  useEffect(() => { if (!isRunning) setRunInput(""); }, [isRunning]);

  useEffect(() => {
    const fallback = defaultTab();
    setLoadedWorkspace(undefined);
    if (!workspaceId) {
      setTabs([fallback]);
      setActiveId(fallback.id);
      setSplit(false);
      setLoadedWorkspace(null);
      return;
    }
    try {
      const saved = JSON.parse(localStorage.getItem(`mantis-terminal-tabs:${workspaceId}`) ?? "null") as { tabs?: TerminalTab[]; activeId?: string; split?: boolean } | null;
      const restored = saved?.tabs?.length ? saved.tabs : [fallback];
      setTabs(restored);
      setActiveId(saved?.activeId && restored.some((tab) => tab.id === saved.activeId) ? saved.activeId : restored[0].id);
      setSplit(Boolean(saved?.split));
      setLoadedWorkspace(workspaceId);
    } catch {
      setTabs([fallback]);
      setActiveId(fallback.id);
      setSplit(false);
      setLoadedWorkspace(workspaceId);
    }
  }, [workspaceId]);
  useEffect(() => { if (!activeId && tabs[0]) setActiveId(tabs[0].id); }, [activeId, tabs]);
  useEffect(() => {
    if (!workspaceId || loadedWorkspace !== workspaceId) return;
    localStorage.setItem(`mantis-terminal-tabs:${workspaceId}`, JSON.stringify({ tabs, activeId, split }));
  }, [workspaceId, loadedWorkspace, tabs, activeId, split]);
  useEffect(() => {
    const stored = workspaceId ? Number.parseInt(localStorage.getItem(`mantis-terminal-height:${workspaceId}`) ?? "", 10) : NaN;
    setTerminalHeight(Number.isFinite(stored) ? Math.max(MIN_TERMINAL_HEIGHT, stored) : DEFAULT_TERMINAL_HEIGHT);
  }, [workspaceId]);
  useEffect(() => { document.documentElement.style.setProperty("--mantis-terminal-height", `${terminalHeight}px`); }, [terminalHeight]);
  useEffect(() => { if (hasOutput) setActiveView("output"); }, [hasOutput]);
  useEffect(() => {
    const focus = () => { if (active) terminals.current.get(active.id)?.focus(); };
    window.addEventListener("mantis:focus-terminal", focus);
    return () => window.removeEventListener("mantis:focus-terminal", focus);
  }, [active]);
  useEffect(() => {
    const runInTerminal = (event: Event) => {
      const path = (event as CustomEvent<string>).detail;
      const socket = active && sockets.current.get(active.id);
      if (!path || !socket || socket.readyState !== WebSocket.OPEN) {
        if (active) setConnectionError(active.id, "Terminal is not connected. Click Reconnect and try again.");
        return;
      }
      setActiveView("terminal");
      socket.send(JSON.stringify({ type: "input", data: `${terminalRunCommand(path, active.shell)}\r` }));
      terminals.current.get(active.id)?.focus();
    };
    window.addEventListener("mantis:run-in-terminal", runInTerminal);
    return () => window.removeEventListener("mantis:run-in-terminal", runInTerminal);
  }, [active]);
  const setConnectionError = (id: string, message: string | null) => setConnectionErrors((current) => { const next = { ...current }; if (message) next[id] = message; else delete next[id]; return next; });
  const add = (shell: TerminalShell) => { const label = shells.find((item) => item.id === shell)?.label ?? shell; const tab = { id: crypto.randomUUID(), name: label, shell }; setTabs((items) => [...items, tab]); setActiveId(tab.id); setActiveView("terminal"); setShellMenuOpen(false); };
  const reorder = (targetId: string) => { if (!draggedId) return; setTabs((items) => reorderTerminalTabs(items, draggedId, targetId)); setDraggedId(null); };
  const close = (id: string) => { sockets.current.get(id)?.close(); sockets.current.delete(id); terminals.current.get(id)?.dispose(); terminals.current.delete(id); setConnectionErrors((current) => { const next = { ...current }; delete next[id]; return next; }); setTabs((items) => { const next = items.filter((tab) => tab.id !== id); if (!next.length) { const replacement = { id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" as TerminalShell }; setActiveId(replacement.id); return [replacement]; } if (id === activeId) setActiveId(next[0].id); return next; }); };
  const rename = () => { if (!active) return; const name = window.prompt("Terminal name", active.name)?.trim(); if (name) setTabs((items) => items.map((item) => item.id === active.id ? { ...item, name } : item)); setMoreOpen(false); };
  const find = (direction = 1) => { const terminal = active && terminals.current.get(active.id); if (!terminal || !findText) return; const matches: number[] = []; const buffer = terminal.buffer.active; for (let line = 0; line < buffer.length; line += 1) if (buffer.getLine(line)?.translateToString().includes(findText)) matches.push(line); if (!matches.length) return; const next = (findMatch + direction + matches.length) % matches.length; setFindMatch(next); terminal.scrollToLine(matches[next]); terminal.selectLines(matches[next], matches[next]); };
  const startResize = (event: ReactPointerEvent<HTMLDivElement>) => { event.preventDefault(); const startY = event.clientY; const startHeight = terminalHeight; const move = (next: PointerEvent) => updateHeight(startHeight - (next.clientY - startY)); const stop = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", stop); }; window.addEventListener("pointermove", move); window.addEventListener("pointerup", stop); };
  const updateHeight = (height: number) => { const next = Math.max(MIN_TERMINAL_HEIGHT, Math.min(Math.round(window.innerHeight * 0.8), Math.round(height))); setTerminalHeight(next); if (workspaceId) localStorage.setItem(`mantis-terminal-height:${workspaceId}`, String(next)); };
  const toggleMaximize = () => { if (maximized) { updateHeight(previousHeight); setMaximized(false); } else { setPreviousHeight(terminalHeight); updateHeight(Math.max(MIN_TERMINAL_HEIGHT, window.innerHeight - 110)); setMaximized(true); } };
  const activeError = active ? connectionErrors[active.id] : undefined;
  const closePanel = () => window.dispatchEvent(new Event("mantis:toggle-terminal"));

  return <section className="terminal-panel" style={{ "--terminal-height": `${terminalHeight}px` } as CSSProperties}>
    <div className="terminal-resize-handle" onPointerDown={startResize} title="Drag to resize bottom panel" />
    <div className="bottom-tabs">
      <button className={`bottom-tab ${activeView === "problems" ? "active" : ""}`} onClick={() => setActiveView("problems")}>Problems <span className="bottom-tab-count">{problemCount}</span></button>
      <button className={`bottom-tab ${activeView === "output" ? "active" : ""}`} onClick={() => setActiveView("output")}>Output{hasOutput && <span className="bottom-tab-count">1</span>}</button>
      <button className={`bottom-tab ${activeView === "terminal" ? "active" : ""}`} onClick={() => setActiveView("terminal")}>Terminal <span className="bottom-tab-count">{tabs.length}</span></button>
      <span className="bottom-tabs-spacer" />
      {activeView === "terminal" && <>
        <div className="terminal-list">
          {tabs.length > 1 && tabs.map((tab) => <button draggable className={tab.id === activeId ? "active" : ""} key={tab.id} onClick={() => setActiveId(tab.id)} onDragStart={() => setDraggedId(tab.id)} onDragOver={(event) => event.preventDefault()} onDrop={() => reorder(tab.id)}>
            <SquareTerminal size={13} />{tab.name}<span onClick={(event) => { event.stopPropagation(); close(tab.id); }} title="Kill terminal"><Trash2 size={12} /></span>
          </button>)}
        </div>
        <div className="terminal-actions">
          <div className="shell-picker"><button onClick={() => setShellMenuOpen((value) => !value)} title="New terminal"><Plus size={15} /><ChevronDown size={12} /></button>{shellMenuOpen && <div className="file-menu-popover"><strong className="terminal-menu-heading">New terminal</strong>{shells.map((shell) => <button className="file-menu-item" key={shell.id} onClick={() => add(shell.id)}><SquareTerminal size={14} /><span>{shell.label}</span></button>)}</div>}</div>
          <button onClick={() => setSplit((value) => !value)} title="Split terminal"><Split size={15} /></button>
          <button onClick={() => active && close(active.id)} title="Kill terminal"><Trash2 size={15} /></button>
          <div className="shell-picker"><button onClick={() => setMoreOpen((value) => !value)} title="Terminal actions"><MoreHorizontal size={15} /></button>{moreOpen && <div className="file-menu-popover"><button className="file-menu-item" onClick={rename}><Settings2 size={14} /><span>Rename terminal</span></button><button className="file-menu-item" onClick={() => { setFindOpen(true); setMoreOpen(false); }}><Search size={14} /><span>Find in terminal</span><kbd>Ctrl+F</kbd></button></div>}</div>
          <button onClick={toggleMaximize} title={maximized ? "Restore bottom panel" : "Maximize bottom panel"}>{maximized ? <Minimize2 size={15} /> : <Maximize2 size={15} />}</button>
          <button onClick={closePanel} title="Close bottom panel"><X size={15} /></button>
        </div>
      </>}
    </div>
    {activeView === "problems" && <div className="terminal-empty">No problems detected.</div>}
    {activeView === "output" && <div className="output-panel output-view"><div className="output-heading"><span>Channel</span><select aria-label="Output channel"><option>Run</option><option>Agent</option><option>Git</option><option>Language Server</option><option>Tasks</option></select>{isRunning && <button onClick={onStop}>Stop</button>}</div><pre>{output || "No output yet."}</pre>{isRunning && <div className="run-input-row"><input aria-label="Running program input" value={runInput} onChange={(event) => setRunInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); const value = runInput; if (!value) return; window.dispatchEvent(new CustomEvent("mantis:run-input", { detail: `${value}\n` })); setRunInput(""); } }} placeholder="Enter input for the running program" /><button onClick={() => { if (!runInput) return; window.dispatchEvent(new CustomEvent("mantis:run-input", { detail: `${runInput}\n` })); setRunInput(""); }}>Send</button></div>}</div>}
    {activeView === "terminal" && <>
      {tabs.length === 1 && <div className="terminal-tabs"><button className="active" onClick={() => setActiveId(tabs[0].id)}>{tabs[0].name}</button></div>}
      {findOpen && <div className="terminal-find-overlay"><Search size={13} /><input autoFocus value={findText} onChange={(event) => { setFindText(event.target.value); setFindMatch(0); }} onKeyDown={(event) => { if (event.key === "Enter") find(event.shiftKey ? -1 : 1); if (event.key === "Escape") setFindOpen(false); }} placeholder="Find in terminal" /><button onClick={() => find(-1)} title="Previous match">↑</button><button onClick={() => find(1)} title="Next match">↓</button><button onClick={() => setFindOpen(false)} aria-label="Close terminal find"><X size={13} /></button></div>}
      <div className={`terminal-views ${split ? "split" : ""}`}>{workspaceId ? tabs.map((tab, index) => <div className="terminal-view-slot" key={tab.id} style={{ display: split ? (index < 2 ? "block" : "none") : tab.id === activeId ? "block" : "none" }}><TerminalView tab={tab} workspaceId={workspaceId} terminalFontSize={terminalFontSize} reconnectKey={reconnects[tab.id] ?? 0} onReady={(id, terminal, socket) => { terminals.current.set(id, terminal); sockets.current.set(id, socket); }} onCommand={onCommandComplete} onStatus={setConnectionError} onFind={() => setFindOpen(true)} /></div>) : <div className="terminal-empty">Open a workspace to start a terminal.</div>}</div>
      {activeError && <div className="terminal-error-label" title={activeError}>{activeError}<button onClick={() => { setConnectionError(active?.id ?? "", null); if (active) setReconnects((current) => ({ ...current, [active.id]: (current[active.id] ?? 0) + 1 })); }}>Reconnect</button></div>}
    </>}
  </section>;
}
