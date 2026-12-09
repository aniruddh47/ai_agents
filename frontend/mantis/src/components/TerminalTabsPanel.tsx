import { useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { FilePlus2, Search, SquareTerminal, Split, Square, X } from "lucide-react";
import "@xterm/xterm/css/xterm.css";
import { api } from "../services/api";
import { terminalSocketUrl, type TerminalShell } from "./terminalTabs";

interface TerminalTab {
  id: string;
  name: string;
  shell: TerminalShell;
}

function TerminalView({ tab, workspaceId, terminalFontSize, onReady, onCommand }: { tab: TerminalTab; workspaceId: string; terminalFontSize: number; onReady: (id: string, terminal: Terminal, socket: WebSocket) => void; onCommand: () => void }) {
  const hostRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!hostRef.current) return;
    const terminal = new Terminal({ theme: { background: "#fbfcfa", foreground: "#334155", cursor: "#2f8f5b", selectionBackground: "#dcefe2" }, fontSize: terminalFontSize, convertEol: true, scrollback: 10_000 });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(hostRef.current);
    const resize = () => { fit.fit(); if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "resize", cols: terminal.cols, rows: terminal.rows })); };
    const socket = new WebSocket(terminalSocketUrl(workspaceId, tab.shell));
    socket.onopen = () => { terminal.writeln("\r\nMantis terminal connected.\r\n"); resize(); };
    socket.onmessage = (event) => { try { const message = JSON.parse(event.data) as { type: string; data?: string }; if (message.type === "output" && message.data) { terminal.write(message.data); onCommand(); } else if (message.type === "error" && message.data) terminal.writeln(`\r\n\x1b[31m${message.data.replace(/\x1b/g, "")}\x1b[0m`); } catch { terminal.writeln("\r\n\x1b[31m[terminal message error]\x1b[0m"); } };
    socket.onerror = () => terminal.writeln("\r\n\x1b[31m[terminal connection failed]\x1b[0m");
    terminal.onData((data) => { if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "input", data })); if (data.includes("\r") || data.includes("\n")) onCommand(); });
    const observer = new ResizeObserver(resize);
    observer.observe(hostRef.current);
    onReady(tab.id, terminal, socket);
    requestAnimationFrame(resize);
    return () => { observer.disconnect(); socket.close(); terminal.dispose(); };
    }, [tab.id, tab.shell, workspaceId, terminalFontSize]);
  return <div ref={hostRef} className="terminal-host" />;
}

export function TerminalTabsPanel({ workspaceId, selection = "", onCommandComplete, terminalFontSize = 12, output = "", isRunning = false, onStop = () => undefined }: { workspaceId: string | null; selection?: string; onCommandComplete: () => void; terminalFontSize?: number; output?: string; isRunning?: boolean; onStop?: () => void }) {
  const [tabs, setTabs] = useState<TerminalTab[]>([{ id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" }]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [split, setSplit] = useState(false);
  const [search, setSearch] = useState("");
  const terminals = useRef(new Map<string, Terminal>());
  const sockets = useRef(new Map<string, WebSocket>());
  const active = tabs.find((tab) => tab.id === activeId) ?? tabs[0];
  useEffect(() => { if (!activeId && tabs[0]) setActiveId(tabs[0].id); }, [activeId, tabs]);
  const add = () => { const shell = (window.prompt("Shell (powershell, cmd, git-bash, wsl)", "powershell")?.trim().toLowerCase() || "powershell") as TerminalShell; const tab = { id: crypto.randomUUID(), name: shell, shell }; setTabs((items) => [...items, tab]); setActiveId(tab.id); };
  const close = (id: string) => { sockets.current.get(id)?.close(); sockets.current.delete(id); terminals.current.get(id)?.dispose(); terminals.current.delete(id); setTabs((items) => { const next = items.filter((tab) => tab.id !== id); if (!next.length) { const replacement = { id: crypto.randomUUID(), name: "PowerShell", shell: "powershell" as TerminalShell }; setActiveId(replacement.id); return [replacement]; } if (id === activeId) setActiveId(next[0].id); return next; }); };
  const rename = (tab: TerminalTab) => { const name = window.prompt("Terminal name", tab.name)?.trim(); if (name) setTabs((items) => items.map((item) => item.id === tab.id ? { ...item, name } : item)); };
  const find = () => { const terminal = active && terminals.current.get(active.id); if (!terminal || !search) return; const buffer = terminal.buffer.active; for (let line = 0; line < buffer.length; line += 1) { if (buffer.getLine(line)?.translateToString().includes(search)) { terminal.scrollToLine(line); terminal.selectLines(line, line); break; } } };
  const runSelected = () => { if (!selection || !active) return; const socket = sockets.current.get(active.id); if (socket?.readyState === WebSocket.OPEN) { socket.send(JSON.stringify({ type: "input", data: selection + "\r" })); onCommandComplete(); } };
  const runTask = async () => { if (!workspaceId || !active) return; const tasks = await api.listTasks(workspaceId); if (!tasks.length) { window.alert("No configured tasks were found."); return; } const answer = window.prompt(`Run task:\n${tasks.map((task, index) => `${index + 1}. ${task.label}`).join("\n")}`, "1"); const index = Number.parseInt(answer ?? "", 10) - 1; const task = tasks[index]; if (!task) return; const terminal = terminals.current.get(active.id); if (!terminal) return; const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin); const socket = new WebSocket(backend.replace(/^http/, "ws") + `/api/v1/development/workspaces/${workspaceId}/tasks/run`); socket.onopen = () => socket.send(JSON.stringify({ task: task.label })); socket.onmessage = (event) => { const message = JSON.parse(event.data) as { type: string; channel?: string; data?: string; status?: string; exit_code?: number | null }; if (message.type === "output") terminal.write(message.channel === "stderr" ? `\x1b[31m${message.data ?? ""}\x1b[0m` : message.data ?? ""); if (message.type === "exit") { terminal.writeln(`\r\n[task ${message.status}] exit code ${message.exit_code ?? "none"}`); onCommandComplete(); socket.close(); } }; socket.onerror = () => terminal.writeln("\r\n\x1b[31m[task failed to connect]\x1b[0m"); };
  return <section className="terminal-panel"><div className="terminal-heading"><span><SquareTerminal size={14} />Terminal</span><div className="terminal-actions"><input value={search} onChange={(event) => setSearch(event.target.value)} onKeyDown={(event) => event.key === "Enter" && find()} placeholder="Find in terminal" aria-label="Find in terminal" /><button onClick={find} title="Search terminal"><Search size={14} /></button><button onClick={runSelected} disabled={!selection || !activeId} title="Run selected text in terminal">Run selected</button><button onClick={() => void runTask()} disabled={!workspaceId} title="Run Task">Tasks</button><button onClick={() => setSplit((value) => !value)} title="Split terminal"><Split size={14} /></button><button onClick={add} title="New terminal"><FilePlus2 size={14} /></button></div></div>{output && <div className="output-panel"><div className="output-heading"><span>Output</span><span className="output-channels">Run · Agent · Git · Language Server · Tasks</span>{isRunning && <button onClick={onStop} title="Stop running task"><Square size={12} />Stop</button>}</div><pre>{output}</pre></div>}<div className="terminal-tabs">{tabs.map((tab) => <button key={tab.id} className={tab.id === activeId ? "active" : ""} onClick={() => setActiveId(tab.id)} onDoubleClick={() => rename(tab)}>{tab.name}<span onClick={(event) => { event.stopPropagation(); close(tab.id); }}><X size={11} /></span></button>)}</div><div className={`terminal-views ${split ? "split" : ""}`}>{workspaceId ? tabs.map((tab, index) => <div className="terminal-view-slot" key={tab.id} style={{ display: split ? (index < 2 ? "block" : "none") : tab.id === activeId ? "block" : "none" }}><TerminalView tab={tab} workspaceId={workspaceId} terminalFontSize={terminalFontSize} onReady={(id, terminal, socket) => { terminals.current.set(id, terminal); sockets.current.set(id, socket); }} onCommand={onCommandComplete} /></div>) : <div className="terminal-empty">Open a workspace to start a terminal.</div>}</div></section>;
}
