export type TerminalShell = "powershell" | "cmd" | "git-bash" | "wsl" | "bash" | "zsh" | "sh";

export interface TerminalTabState {
  id: string;
  name: string;
  shell: TerminalShell;
}

export const runnableExtensions = new Set([
  ".py", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx",
  ".java", ".c", ".cc", ".cpp", ".cxx", ".go", ".rs", ".rb", ".php",
  ".ps1", ".sh", ".bash", ".kt", ".kts", ".html", ".htm", ".svg",
]);

export function isRunnablePath(path: string): boolean {
  const normalized = path.replace(/\\/g, "/").toLowerCase();
  const dot = normalized.lastIndexOf(".");
  return dot >= 0 && runnableExtensions.has(normalized.slice(dot));
}

export function reorderTerminalTabs(tabs: TerminalTabState[], draggedId: string, targetId: string): TerminalTabState[] {
  if (draggedId === targetId) return tabs;
  const from = tabs.findIndex((tab) => tab.id === draggedId);
  const to = tabs.findIndex((tab) => tab.id === targetId);
  if (from < 0 || to < 0) return tabs;
  const next = [...tabs];
  const [dragged] = next.splice(from, 1);
  next.splice(to, 0, dragged);
  return next;
}

export function terminalSocketUrl(workspaceId: string, shell: TerminalShell): string {
  const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin);
  return `${backend.replace(/^http/, "ws")}/api/v1/development/workspaces/${workspaceId}/terminal?shell=${encodeURIComponent(shell)}`;
}

export function terminalRunCommand(path: string, shell: TerminalShell): string {
  const escaped = shell === "powershell"
    ? `'${path.replace(/'/g, "''")}'`
    : shell === "cmd"
      ? `"${path.replace(/"/g, '""')}"`
      : `'${path.replace(/'/g, "'\\''")}'`;
  const lower = path.toLowerCase();
  if (/\.(html?|svg)$/i.test(lower)) {
    if (shell === "powershell") return `Start-Process ${escaped}`;
    if (shell === "cmd") return `start "" ${escaped}`;
    return `xdg-open ${escaped}`;
  }
  if (/\.(m?js|cjs)$/i.test(lower)) return `node ${escaped}`;
  if (/\.(tsx?|jsx|mts|cts)$/i.test(lower)) return `npx --no-install tsx ${escaped}`;
  if (lower.endsWith(".java")) return `java ${escaped}`;
  if (lower.endsWith(".go")) return `go run ${escaped}`;
  if (lower.endsWith(".rb")) return `ruby ${escaped}`;
  if (lower.endsWith(".php")) return `php ${escaped}`;
  if (lower.endsWith(".ps1")) return `powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File ${escaped}`;
  if (/\.(sh|bash)$/i.test(lower)) return `bash ${escaped}`;
  if (/\.(c|cc|cpp|cxx|rs|kt|kts)$/i.test(lower)) {
    const compiler = /\.(rs)$/i.test(lower) ? "rustc" : /\.(kt|kts)$/i.test(lower) ? "kotlinc" : lower.endsWith(".c") ? "gcc" : "g++";
    const token = Math.abs(Array.from(path).reduce((hash, char) => ((hash << 5) - hash + char.charCodeAt(0)) | 0, 0)).toString(36);
    if (shell === "powershell") {
      const output = /\.(kt|kts)$/i.test(lower) ? `$env:TEMP\\mantis-run-${token}.jar` : `$env:TEMP\\mantis-run-${token}.exe`;
      const compile = compiler === "kotlinc" ? `${compiler} ${escaped} -include-runtime -d $o` : `${compiler} ${escaped} -o $o`;
      const launch = compiler === "kotlinc" ? `java -jar $o` : `& $o`;
      return `$o='${output}'; ${compile}; if ($LASTEXITCODE -eq 0) { ${launch} }; Remove-Item $o -Force -ErrorAction SilentlyContinue`;
    }
    const output = shell === "cmd" ? `%TEMP%\\mantis-run-${token}.${compiler === "kotlinc" ? "jar" : "exe"}` : `/tmp/mantis-run-${token}.${compiler === "kotlinc" ? "jar" : "bin"}`;
    const compile = compiler === "kotlinc" ? `${compiler} ${escaped} -include-runtime -d "${output}"` : `${compiler} ${escaped} -o "${output}"`;
    const launch = compiler === "kotlinc" ? `java -jar "${output}"` : `"${output}"`;
    return shell === "cmd" ? `${compile} && ${launch} & del /q "${output}"` : `${compile} && ${launch}; rm -f "${output}"`;
  }
  return `python -u ${escaped}`;
}
