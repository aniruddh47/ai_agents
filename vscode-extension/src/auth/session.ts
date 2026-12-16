import * as vscode from "vscode";
import { fetchWithTimeout } from "../client/http";

export class SessionManager {
  private token: string | undefined;
  private pending: Promise<string> | undefined;

  public constructor(private readonly getBaseUrl: () => string, private readonly output: vscode.OutputChannel) {}

  public async getToken(signal?: AbortSignal): Promise<string> {
    if (this.token) return this.token;
    this.pending ??= this.establish(signal).finally(() => { this.pending = undefined; });
    return this.pending;
  }

  public reset(): void {
    this.token = undefined;
  }

  private async establish(signal?: AbortSignal): Promise<string> {
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Begin session authentication.`);
    const response = await fetchWithTimeout(`${this.getBaseUrl()}/api/v1/session`, { signal }, 30_000);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Session response received: HTTP ${response.status}.`);
    if (!response.ok) throw new Error(`Mantis session initialization failed (${response.status}).`);
    const payload = await response.json() as { token?: string };
    if (!payload.token) throw new Error("Mantis did not return a session token.");
    this.token = payload.token;
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Session authentication successful.`);
    return payload.token;
  }
}
