# Autonomous Agent Gap Analysis

| Capability | Current evidence | Gap | Priority |
|---|---|---|---|
| Task decomposition | Agent loop/checklist/plan state | Needs durable structured plan and dependencies | High |
| Dynamic tools | Repository inspection tools | Tool registry is narrow; no native editor/diagnostics tools | High |
| Observation loop | bounded workflow and worker events | No complete observe-test-correct loop | High |
| Multi-file editing | structured ChangeSet | Present behind approval; conflict/partial semantics need extension adapter | High |
| Test/build verification | runner/service APIs | Agent does not autonomously run approved tests and interpret results | High |
| Self-correction | no robust corrective graph | Add bounded repair attempts and stop reasons | High |
| Checkpoints/resume | RunStore/supervisor | Worker failure can require status reconciliation; semantic resume is limited | High |
| Human approval | edit/agent approval endpoints | Good foundation; native VS Code UX needed | Medium |
| Context optimization | bounded ContextService/redaction | No ranking, semantic index, incremental index or LSP-backed symbols | High |
| Loop prevention | budgets/repeated failures | Add explicit per-tool/per-step idempotency and terminal conditions | High |
| Long-term project memory | SQLite conversations/runs | No project knowledge memory/RAG | Medium |
| Final verification | prompt asks not to claim unverified work | Add machine-recorded acceptance evidence | High |

## Recommended LangGraph workflow

`intake -> classify -> scope/permission -> collect context -> plan -> inspect -> propose -> human approval -> apply -> run selected verification -> observe -> bounded repair or complete -> summarize`. Use existing `WorkspaceService`, `ContextService`, `RepositoryTools`, `EditService`, `CheckpointService`, `RunStore` and `ModelGateway`. Add explicit typed node outputs, event persistence, idempotency keys, per-node budgets and durable completion/error transitions.
