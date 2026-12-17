# Recommended Implementation Roadmap

| Phase | Objective | Main existing files | New work | Acceptance |
|---|---|---|---|---|
| 1 | Architecture preparation | backend API/schemas/services, `api.ts` | freeze protocol, split router contracts, define extension message schema | documented compatibility contract |
| 2 | Extension foundation | launcher/configs | extension manifest, `extension.ts`, backend lifecycle manager | installable dev extension starts/stops local backend |
| 3 | Sidebar/chat | assistant components/types | WebviewView and postMessage bridge | chat renders with token/error states |
| 4 | FastAPI integration | `api.ts`, auth/session routes | extension HTTP client and token refresh | health/model status works per VS Code window |
| 5 | Workspace/editor context | `WorkspaceService`, ContextService | active editor/selection/dirty version collector | context is explicit and redacted |
| 6 | Ask/Plan/Edit | `DevelopmentAgent`, EditService | mode routing and native context adapter | Ask/Plan answer; Edit proposal generated |
| 7 | Native diff/approvals | ChangeSet/checkpoint services | `WorkspaceEdit`/diff/accept/reject/undo bridge | stale/dirty buffers are protected |
| 8 | Tools | RepositoryTools, execution/Git services | native diagnostics/files/terminal/Git adapters | tool permissions and audit events |
| 9 | Autonomous mode | agent loop/worker/run store | structured LangGraph observe/act loop | bounded multi-step task with stop reasons |
| 10 | Verification | tests/runner | test/build/lint tool results and repair node | machine-recorded verification |
| 11 | Memory/context | conversations/run store/context | project index/ranking and compaction | large repo context stays within budget |
| 12 | Security | security.py, workspace policy | extension trust/permissions, secret-safe logs, transport hardening | security review and negative tests |
| 13 | Packaging | frontend configs/scripts | VSIX build/sign/release, upgrade/multi-window policy | reproducible VSIX and install test |

Preserve browser Mantis throughout. Do not duplicate model/agent logic in TypeScript unless a later requirement proves the local backend cannot be managed.
