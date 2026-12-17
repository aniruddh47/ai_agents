# Tools and Function Calling

## Existing capabilities

| Capability | Implementation | Agent-callable? | VS Code equivalent/status |
|---|---|---|---|
| list files | RepositoryTools.list_files / WorkspaceService | Yes in agent inspection path | workspace.fs/findFiles |
| read file | RepositoryTools.read_file / WorkspaceService | Yes | workspace.openTextDocument |
| search code | RepositoryTools.search_code / WorkspaceService | Yes | workspace.findTextInFiles or ripgrep bridge |
| inspect repository | RepositoryTools.inspect_repository | Yes | extension host workspace metadata |
| dependency scan | RepositoryTools.get_dependencies | Yes | package manifests/extension host |
| save/create/move/copy/delete | workspace API/services | Backend/frontend callable; approval policy varies | WorkspaceEdit/workspace.fs |
| edit proposal | EditService and agent loop edit action | Yes, proposal only before approval | WorkspaceEdit + vscode.diff |
| run Python/JavaScript buffer | ExecutionService/CodeRunner | Backend endpoint; not evidence of autonomous permission | tasks/terminal with explicit approval |
| interactive terminal | TerminalService WebSocket | User-facing, intentionally not unrestricted agent tool | window.createTerminal |
| Git status/diff/stage | GitService/routes | Backend/frontend; autonomous mutation restricted | Source Control API |
| diagnostics/LSP | DiagnosticsService/LSP bridge | Service surface, not a complete agent tool | languages APIs |
| events/stream | RunStore SSE and WebSockets | Progress transport | Webview message bridge |

## Important distinction

A backend endpoint is not automatically an autonomous tool. The agent repository tool registry is narrower than the full development API. In particular, terminal, Git mutation, test/build/lint and native diagnostics need explicit policy and approval before being exposed to an autonomous workflow.

## Tool schemas and errors

Inputs are primarily Pydantic models with path/query constraints, max lengths and enum values. Tool results are dictionaries or typed result models and are journaled for durable runs. Framework errors are categorized and redacted. Add tool IDs, idempotency keys, permission scopes, timeout and cancellation metadata before making the tool surface public to an extension agent.

## Recommended extension tool boundary

Expose native tools through an extension-host adapter, not directly in the Webview: active document, selected text, diagnostics, symbols, references, WorkspaceEdit, terminal/task execution and Git. Every mutating tool should return a preview/proposal and require a user decision.

