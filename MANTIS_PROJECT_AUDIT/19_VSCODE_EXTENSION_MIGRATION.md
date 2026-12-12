# VS Code Extension Migration Assessment

## Recommended architecture

Choose **Option B with an A/B fallback**: a VS Code extension host launches/manages the local FastAPI backend when needed, while the Webview and extension host communicate through typed messages. Keep agent/provider/workspace policy in Python. Use VS Code-native APIs for editor buffers, diffs, terminal, diagnostics and Git.

```mermaid
flowchart LR
  Ext[VS Code extension host]
  View[React Webview]
  Bridge[postMessage bridge]
  Backend[local FastAPI/Mantis backend]
  Native[VS Code APIs\neditor/workspace/terminal/diagnostics/Git]
  Groq[Groq via ModelGateway]
  View <--> Bridge <--> Ext
  Ext <--> Backend
  Ext --> Native
  Backend --> Groq
```

## Feature mapping

| Required feature | Existing source | Status | VS Code replacement/adapter |
|---|---|---|---|
| Activity Bar/chat | `App.tsx`, assistant components | Existing browser UI | `contributes.viewsContainers` + WebviewView |
| Ask/Plan | `development.py`, `DevelopmentAgent`, `api.ts` | Connected | Reuse REST client and context adapter |
| Edit/approval/diff | `EditService`, `UnifiedAssistantPanel` | Connected with approval | `WorkspaceEdit`, `TextEditor.edit`, `vscode.diff` |
| Active/selected/dirty context | renderer store/editor manager | Partial | extension host `window.activeTextEditor`, selection, document version |
| Files/explorer | `WorkspaceService`, React explorer | Connected browser | VS Code workspace/fs APIs |
| Terminal | `terminal_service.py`, xterm panel | User terminal connected | `window.createTerminal`; keep backend only if remote shell needed |
| Diagnostics | API surface/schema exists; feature audit says not implemented | Incomplete | `languages.getDiagnostics`, diagnostic collection |
| Git | `git_service.py`, GitPanel | Partial | VS Code Git extension API or source-control API |
| Streaming/stop/retry | SSE/WebSocket surfaces | Partial | message bridge + AbortController/cancel route |
| History/usage | conversation service + API | Backend/basic UI | Webview state plus backend persistence |
| Permissions | security/path/approval | Partial | extension trust + explicit permission UI |
| Packaging | no VS Code manifest | Not started | new extension `package.json`, `extension.ts`, build/VSIX pipeline |

## Files to keep, adapt, replace

- Keep: `backend/providers`, `backend/core`, `backend/agents/development`, `backend/services/context_service.py`, `workspace_service.py`, `edit_service.py`, `checkpoint_service.py`, `conversation_service.py`, `run_store.py`, `agent_supervisor.py`, schemas and API contracts.
- Adapt: `frontend/mantis/src/services/api.ts`, `UnifiedAssistantPanel.tsx`, assistant types/store, runtime status, settings and progress components.
- Replace with native APIs: file explorer operations, Monaco editor, xterm terminal, diagnostics, Git UI, folder picker and Electron preload.
- New: `vscode-extension/package.json`, `src/extension.ts`, backend lifecycle manager, message protocol, context collector, native edit/diff adapter, permission manager, tests and packaging config.

## Multi-window and unsaved buffers

Each VS Code window must have a workspace identity and backend session correlation. Never send disk content when an active document is dirty without explicitly sending the in-memory text/version. Before applying a proposal, compare document version/hash; use native `WorkspaceEdit` and show a native diff/confirmation. A second window must not reuse another window's workspace or cancellation state.
