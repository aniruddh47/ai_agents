# Database and Memory

## Persistence stores

| Store | Implementation | Purpose | Survives backend restart |
|---|---|---|---|
| Conversations | `ConversationService` SQLite | conversations, messages, model/usage metadata | Yes, local app data |
| Agent tasks | `AgentTaskStore` SQLite | task state for approval/undo/task history | Yes |
| Runs | `RunStore` SQLite WAL | run rows, event journal, action journal, plan items | Yes |
| Checkpoints | `CheckpointService` JSON/path-backed service | original/applied content and hashes for edit recovery | Intended yes; scope differs by mode |
| History | `HistoryService` local storage | file versions/history | Yes where storage is available |
| Diagnostics | logging/diagnostics path | redacted diagnostic records | Configured local file |
| UI preferences | Zustand/local browser storage | editor font/wrap and local preferences | Browser/Electron profile dependent |

## Run database schema

```mermaid
erDiagram
  runs ||--o{ run_events : has
  runs ||--o{ actions : journals
  runs ||--o{ checkpoints : records
  runs ||--o{ plan_items : contains
  runs {
    text run_id PK
    text workspace_id
    text task
    text status
    text phase
    text created_at
    text updated_at
    text heartbeat_at
    text worktree_path
    text budgets_json
    text error
    text state_json
  }
  run_events { text run_id PK; int seq PK; text type; text payload_json; text ts }
  actions { text action_id PK; text run_id; text tool; text args_json; text status; text result_json; text ts }
  checkpoints { text run_id PK; int seq PK; text phase; int message_count; text staged_json; text ts }
  plan_items { text run_id PK; text item_key PK; text item; text status; text ts }
```

## Memory characteristics

Conversation memory is explicit prior messages, limited by request schema and route logic. Agent memory is durable task/run state, not a semantic long-term project memory. ContextService scans bounded workspace files and redacts secrets; no embeddings/vector database/RAG pipeline was found. Application restart preserves SQLite state, but an interrupted provider call or uncommitted in-memory edit checkpoint may require reconciliation.

## Privacy

Run and conversation stores call redaction helpers for secret-shaped content. `.env`, SSH/private keys and credential-like content are excluded by workspace/context policies. Audit documentation excludes actual runtime database contents and private conversation records.
