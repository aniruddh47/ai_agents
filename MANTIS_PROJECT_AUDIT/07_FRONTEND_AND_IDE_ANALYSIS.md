# Frontend and Existing IDE Analysis

## Renderer composition

frontend/mantis/src/main.tsx mounts App. App.tsx composes the activity/sidebar layout, workspace picker, explorer, Monaco editor tabs, assistant, productivity panels, Git panel, terminal panel and runtime status. Zustand in useMantisStore.ts owns workspace/files/tabs/dirty content and editor settings. services/api.ts centralizes fetch, session token, REST wrappers and SSE event parsing.

## Major components

| Component | Inputs/events | Backend/native dependencies | VS Code outcome |
|---|---|---|---|
| UnifiedAssistantPanel | task text, mode, active file, selection, context refs; submit/approve/reject/pause/cancel | chat/edit/agent routes, Monaco DiffEditor | Reuse as Webview; host owns document context and native apply |
| TerminalTabsPanel | terminal tabs, input/resize/close | terminal WebSocket, xterm | Replace with VS Code Terminal or keep a read-only custom view |
| GitPanel | workspace, status, diff, stage/unstage | Git routes | Prefer Source Control API and native diff |
| ProductivityPanel | todos/dependencies/history/help | productivity/history/diagnostic routes | Reuse UI; map to VS Code Problems/tasks/history |
| RuntimeStatus | backend/model health | health/model-test routes | Reuse presentation; extension host lifecycle provides truth |
| App editor/explorer | file selection, dirty/save, create folder/file | workspace/file routes, Monaco | Replace storage/editor with VS Code workspace/editor APIs |
| lsp.ts | initialize/change/diagnostics messages | LSP WebSocket | Prefer VS Code language service; only retain for remote language bridge |

## Browser/Electron split

The browser cannot use a native folder picker, so it accepts a typed path and relies on backend trust. Electron exposes a narrow preload bridge for native folder selection and platform data; context isolation, sandbox and disabled Node integration are configured. A VS Code extension should not carry Electron code.

## Current UI gaps

Feature documentation identifies partial explorer CRUD UI, search filters/replace UX, Git mutation flows, diagnostics/Problems, debugger, richer history controls, streaming/cancellation and extension packaging. The renderer also contains a light-theme-only settings path; this is UI behavior, not an evidence of full theme support.

## Webview migration rules

Keep pure React presentation, assistant types, Markdown, utility logic and API DTOs. Move file writes, active editor/selection, diff, terminal, diagnostics, Git, folder selection and document version checks into extension-host messages. Never let a Webview independently assume disk state when the active document is dirty.

