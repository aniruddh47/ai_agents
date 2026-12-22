import * as vscode from "vscode";

type Side = "original" | "proposed";

/** In-memory, read-only native diffs. No proposal content is written to the workspace. */
export class EditPreviewManager implements vscode.TextDocumentContentProvider, vscode.Disposable {
  private readonly contents = new Map<string, string>();
  private readonly pendingPreviewUris = new Map<string, Set<string>>();
  private readonly changed = new vscode.EventEmitter<vscode.Uri>();
  private readonly registration: vscode.Disposable;
  public readonly onDidChange = this.changed.event;

  public constructor() {
    this.registration = vscode.workspace.registerTextDocumentContentProvider("mantis-edit-preview", this);
  }

  public provideTextDocumentContent(uri: vscode.Uri): string { return this.contents.get(uri.toString()) ?? ""; }

  public async show(proposalId: string, path: string, original: string, proposed: string, create: boolean, closeWhenResolved = false): Promise<void> {
    const safeName = path.replace(/[\\/]/g, "_");
    const oldUri = this.uri(proposalId, safeName, "original", create ? "" : original);
    const newUri = this.uri(proposalId, safeName, "proposed", proposed);
    if (closeWhenResolved) {
      const tracked = this.pendingPreviewUris.get(proposalId) ?? new Set<string>();
      tracked.add(oldUri.toString());
      tracked.add(newUri.toString());
      this.pendingPreviewUris.set(proposalId, tracked);
    }
    await vscode.commands.executeCommand("vscode.diff", oldUri, newUri, `${path} \u00b7 Mantis proposal`, { preview: true, preserveFocus: false });
  }

  public async closeProposal(proposalId: string): Promise<void> {
    const tracked = this.pendingPreviewUris.get(proposalId);
    if (!tracked) return;
    const tabs = vscode.window.tabGroups.all.flatMap((group) => group.tabs);
    for (const tab of tabs) {
      const input = tab.input as { original?: vscode.Uri; modified?: vscode.Uri };
      const uris = [input?.original, input?.modified];
      if (uris.some((uri) => uri?.scheme === "mantis-edit-preview" && tracked.has(uri.toString()))) {
        await vscode.window.tabGroups.close(tab);
      }
    }
    for (const uri of tracked) this.contents.delete(uri);
    this.pendingPreviewUris.delete(proposalId);
  }

  public dispose(): void { this.contents.clear(); this.pendingPreviewUris.clear(); this.changed.dispose(); this.registration.dispose(); }

  private uri(proposalId: string, name: string, side: Side, content: string): vscode.Uri {
    const uri = vscode.Uri.from({ scheme: "mantis-edit-preview", authority: proposalId, path: `/${side}/${name}` });
    this.contents.set(uri.toString(), content);
    this.changed.fire(uri);
    return uri;
  }
}
