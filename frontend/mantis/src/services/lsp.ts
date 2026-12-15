export interface LspDiagnostic {
  range: { start: { line: number; character: number }; end: { line: number; character: number } };
  message: string;
  severity?: 1 | 2 | 3 | 4;
  source?: string;
}

export interface LspMarker {
  startLineNumber: number;
  startColumn: number;
  endLineNumber: number;
  endColumn: number;
  message: string;
  severity: number;
  source?: string;
}

export function toFileUri(root: string, relativePath: string): string {
  const fullPath = `${root.replace(/\\/g, "/").replace(/\/$/, "")}/${relativePath.replace(/\\/g, "/").replace(/^\//, "")}`;
  const absolute = /^[A-Za-z]:\//.test(fullPath) ? `/${fullPath}` : fullPath;
  return `file://${absolute.split("/").map((part, index) => index === 0 ? "" : encodeURIComponent(part)).join("/")}`;
}

export function diagnosticsToMarkers(diagnostics: LspDiagnostic[]): LspMarker[] {
  return diagnostics.map((diagnostic) => ({
    startLineNumber: diagnostic.range.start.line + 1,
    startColumn: diagnostic.range.start.character + 1,
    endLineNumber: diagnostic.range.end.line + 1,
    endColumn: Math.max(diagnostic.range.end.character + 1, diagnostic.range.start.character + 2),
    message: diagnostic.message,
    severity: diagnostic.severity ?? 1,
    source: diagnostic.source,
  }));
}

export class LspClient {
  private socket: WebSocket | null = null;
  private version = 1;
  private requestId = 1;
  private pending = new Map<number, { resolve: (value: unknown) => void; reject: (error: Error) => void; timer: number }>();

  constructor(
    private readonly workspaceId: string,
    private readonly language: string,
    private readonly workspaceRoot: string,
    private readonly path: string,
    private readonly onDiagnostics: (path: string, diagnostics: LspDiagnostic[]) => void,
    private readonly onStatus: (message: string) => void,
  ) {}

  async connect(content: string): Promise<void> {
    const backend = import.meta.env.VITE_BACKEND_URL ?? (window.location.protocol === "file:" ? "http://127.0.0.1:8001" : window.location.origin);
    const { websocketProtocols } = await import("./api");
    this.socket = new WebSocket(`${backend.replace(/^http/, "ws")}/api/v1/development/workspaces/${this.workspaceId}/lsp?language=${encodeURIComponent(this.language)}`, await websocketProtocols());
    this.socket.onopen = () => {
      const rootUri = toFileUri(this.workspaceRoot, "");
      this.send({ jsonrpc: "2.0", id: this.requestId++, method: "initialize", params: { processId: null, rootUri, workspaceFolders: [{ uri: rootUri, name: this.workspaceRoot.split(/[\\/]/).pop() ?? "workspace" }], capabilities: {} } });
      this.send({ jsonrpc: "2.0", method: "initialized", params: {} });
      this.send({ jsonrpc: "2.0", method: "textDocument/didOpen", params: { textDocument: { uri: toFileUri(this.workspaceRoot, this.path), languageId: this.language, version: this.version, text: content } } });
    };
    this.socket.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data) as { id?: number; result?: unknown; error?: { message?: string }; type?: string; message?: string; method?: string; params?: { uri?: string; diagnostics?: LspDiagnostic[] } };
        if (message.type === "lsp_status" || message.type === "lsp_error") { this.onStatus(message.message ?? "Language server unavailable."); return; }
        if (typeof message.id === "number") {
          const pending = this.pending.get(message.id);
          if (pending) {
            window.clearTimeout(pending.timer);
            this.pending.delete(message.id);
            if (message.error) pending.reject(new Error(message.error.message ?? "Language-server request failed."));
            else pending.resolve(message.result);
          }
          return;
        }
        if (message.method === "textDocument/publishDiagnostics" && message.params?.diagnostics) this.onDiagnostics(this.path, message.params.diagnostics);
      } catch { this.onStatus("Language server returned an invalid message."); }
    };
    this.socket.onerror = () => this.onStatus(`Language service unavailable for ${this.language}. Install the configured language server.`);
  }

  update(content: string): void {
    this.version += 1;
    this.send({ jsonrpc: "2.0", method: "textDocument/didChange", params: { textDocument: { uri: toFileUri(this.workspaceRoot, this.path), version: this.version }, contentChanges: [{ text: content }] } });
  }

  request(method: string, params: Record<string, unknown>): Promise<unknown> {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return Promise.reject(new Error("Language server is not connected."));
    const id = this.requestId++;
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id);
        reject(new Error("Language-server request timed out."));
      }, 8_000);
      this.pending.set(id, { resolve, reject, timer });
      this.send({ jsonrpc: "2.0", id, method, params });
    });
  }

  close(): void {
    if (!this.socket) return;
    this.send({ jsonrpc: "2.0", method: "textDocument/didClose", params: { textDocument: { uri: toFileUri(this.workspaceRoot, this.path) } } });
    this.socket.close();
    this.socket = null;
    for (const pending of this.pending.values()) {
      window.clearTimeout(pending.timer);
      pending.reject(new Error("Language server disconnected."));
    }
    this.pending.clear();
  }

  private send(message: Record<string, unknown>): void {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }
}
