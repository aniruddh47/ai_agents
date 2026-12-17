# System Architecture

## Evidence-backed component map

```mermaid
flowchart LR
  User[User]
  Browser[React/Vite renderer\nfrontend/mantis/src]
  Electron[Electron shell\nfrontend/mantis/electron]
  API[FastAPI app\nbackend/main.py]
  DevAPI[Development router\nbackend/api/development.py]
  Workspace[WorkspaceService\npath/sensitive-file policy]
  Context[ContextService\nbounded redacted context]
  Agent[DevelopmentAgent A06\nbackend/agents/development]
  Services[Edit/Agent/Task/Execution/Git/Terminal services]
  Gateway[ModelGateway]
  Provider[GroqProvider + LiteLLM]
  Groq[Groq OpenAI-compatible API]
  DB[(SQLite stores)]
  Worker[backend.worker.py\nsubprocess worker]

  User --> Browser
  User --> Electron
  Electron --> Browser
  Browser -->|REST + SSE/WebSocket| API
  API --> DevAPI
  DevAPI --> Workspace
  DevAPI --> Context
  DevAPI --> Services
  DevAPI --> Agent
  Agent --> Gateway
  Gateway --> Provider
  Provider --> Groq
  Services --> DB
  Agent --> DB
  API --> Worker
  Worker --> Gateway
  Worker --> DB
```

## Runtime boundaries

- FastAPI binds to loopback and exposes `/health`, framework endpoints and `/api/v1/development/*`.
- The browser renderer never receives the provider key. It obtains a short-lived process session token from `/api/v1/session` and sends `X-Development-Token`; WebSockets use the token as a subprotocol.
- Workspace paths are registered by the backend and resolved relative to an authorized workspace. Sensitive files, traversal, links/junctions, binaries and oversized content are filtered.
- User terminal and bounded Python/JavaScript execution are distinct from autonomous agent tools. Agent approval paths protect proposed edits and commands.
- SQLite is local persistence, not a remote service. Conversation storage, task storage and run storage are separate concerns.

## Request lifecycle

```mermaid
sequenceDiagram
  participant UI as React/Webview
  participant API as FastAPI
  participant S as Development API
  participant A as DevelopmentAgent / AgentService
  participant C as Context/Workspace
  participant G as ModelGateway
  participant L as Groq/LiteLLM
  participant P as SQLite/checkpoints
  UI->>API: authenticated REST or WebSocket request
  API->>S: validate request and workspace
  S->>C: read bounded context / validate paths
  S->>A: chat, edit or agent request
  A->>G: profile + messages + structured output
  G->>L: provider request with retry/normalization
  L-->>G: response or categorized provider error
  G-->>A: normalized content/usage
  A->>P: conversation, task, event/checkpoint
  A-->>S: result/proposal/pending approval
  S-->>UI: JSON or SSE event
```

## Architectural observations

The strongest stable boundary is `ModelGateway`; routes and agents do not need to know LiteLLM details. The main coupling is the large `backend/api/development.py` router, which acts as controller, authorization gate and service coordinator. A VS Code extension should consume this boundary through a typed client while moving editor-specific context and mutation decisions into the extension host.
