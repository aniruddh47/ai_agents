# Mantis Architecture

Mantis is the A06 Development Agent client. It is deliberately separated into a desktop renderer, a thin Electron shell, and the existing FastAPI agent framework.

```text
React/Vite renderer
  ├─ Zustand UI state
  ├─ Monaco editor
  ├─ Xterm run-output panel
  └─ REST calls to FastAPI
       └─ /api/v1/development
            ├─ WorkspaceService (authorized workspace-relative files)
            ├─ ContextService (bounded, secret-aware context)
            └─ DevelopmentAgent (A06)
                 └─ ModelGateway → Groq approved models
```

## Boundaries

- The renderer never receives the Groq API key and does not call Groq directly.
- Electron uses `contextIsolation`, `sandbox`, and `nodeIntegration: false`. Only workspace selection and platform information cross the preload bridge.
- Workspace paths are registered server-side and file operations are constrained to the resolved workspace root.
- `.env`, SSH keys, private-key extensions, ignored directories, binary files, and oversized files are excluded from assistant context and file operations.
- Ask and Plan are read-only assistant modes. Terminal commands are accepted only from the user-facing terminal session; the AI workflow does not execute commands or make Git changes.
- The Run action accepts the current Python or JavaScript buffer only. It uses a direct interpreter process, a ten-second timeout, bounded output, and no shell command input.
- The A06 Development Agent uses the `reasoning` profile (`openai/gpt-oss-20b`) without fallback to the other approved model, so a requested mode cannot silently change models.

## API surface

- `GET /api/v1/development/health`
- `GET /api/v1/development/capabilities`
- `POST /api/v1/development/workspaces/open`
- `GET /api/v1/development/workspaces/{workspace_id}/files`
- `GET /api/v1/development/workspaces/{workspace_id}/file?path=...`
- `POST /api/v1/development/workspaces/{workspace_id}/file`
- `POST /api/v1/development/workspaces/{workspace_id}/search`
- `POST /api/v1/development/workspaces/{workspace_id}/run`
- `POST /api/v1/development/chat`

The endpoint returns complete assistant responses in Phase 1. Streaming, explicit plans, LSP, diagnostics, and workflow graphs remain later work.
