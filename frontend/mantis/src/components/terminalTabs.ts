export type TerminalShell = "powershell" | "cmd" | "git-bash" | "wsl" | "bash" | "zsh" | "sh";

export function terminalSocketUrl(workspaceId: string, shell: TerminalShell): string {
  const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin);
  return `${backend.replace(/^http/, "ws")}/api/v1/development/workspaces/${workspaceId}/terminal?shell=${encodeURIComponent(shell)}`;
}
