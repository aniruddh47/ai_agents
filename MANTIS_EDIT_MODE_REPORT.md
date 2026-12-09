# Mantis Phase M4 — AI Edit Mode and Change Management Report

## Status

Implemented on the existing `aniruddh` branch. No branch was created and no commit, push or merge was performed.

## Workflow

```text
START
  → Validate request/workspace
  → Collect supplied context
  → Generate structured GPT-OSS change set
  → Validate paths, secrets, binary files, hashes and size
  → Calculate actual diff statistics
  → Await explicit user approval
  → Check unsaved buffers and current hashes
  → Create checkpoint and apply selected changes
  → Refresh editor/explorer state
  → Undo only when applied hashes still match
  → END
```

The proposal graph is implemented with LangGraph `StateGraph`. Model calls use the centralized `ModelGateway`, profile `reasoning`, model `openai/gpt-oss-20b`, and `allow_fallback=False`. Structured-output correction is bounded at two attempts; provider retries remain owned by the gateway.

## Implemented features

- Edit Mode is enabled in the assistant panel.
- Active-file and selected-code context are sent to the proposal workflow.
- New and existing files, including multi-file change sets, are supported.
- Monaco side-by-side diff review shows actual original/proposed content and calculated additions/deletions.
- Per-file Accept/Reject, Accept All and Reject All are wired to real API state.
- Approval is blocked for traversal paths, sensitive files, binary files, invalid hashes, duplicate approvals and dirty editor buffers.
- Multi-file application is checkpointed and partial write failures are rolled back where possible.
- Undo verifies applied hashes, preserves unrelated later edits, removes unchanged AI-created files, and rejects repeated undo.
- Local SQLite conversation history supports create, list, reopen, rename, delete and message persistence with common credential-pattern redaction.
- Agent Mode remains explicitly pending and does not gain autonomous shell execution.

## API changes

- Existing `/api/v1/development/edit/propose`, `/edit/{task_id}/apply`, `/reject` and `/undo` now use the expanded change-set contract.
- Apply requests accept `unsaved_paths` and return conflict/approval errors with stable codes.
- Added `/api/v1/development/conversations` CRUD and `/messages` persistence routes.
- Capabilities now report Edit Mode as `approval_required` and Agent Mode as `pending`.

## Security mechanisms

- Workspace-relative path normalization and traversal rejection.
- Existing workspace symlink/junction, size, encoding and sensitive-file protections reused.
- No AI-generated deletion operation.
- No shell, package installation, Git commit, push or merge from Edit Mode.
- GPT-OSS-only model selection with fallback disabled.
- Original and applied content hashes are recorded in checkpoints.
- Stale external modifications, unsaved buffers and post-approval undo conflicts are rejected.

## Verification

| Feature | Implementation status | Actual test | Result | Remaining limitation |
|---|---|---|---|---|
| Structured Edit LangGraph | Implemented | Mock gateway integration | Passed | Pending-task recovery after backend restart is not complete |
| Single-file modification | Implemented | Synthetic API workspace | Passed | Native click-through pending |
| Rejection | Implemented | Disk content checked after reject | Passed | None known in backend path |
| New file | Implemented | Synthetic create/apply/undo | Passed | Explorer refresh needs desktop click-through |
| Multi-file approval | Implemented | Partial accept then undo | Passed | None known in backend path |
| Conflict detection | Implemented | External disk edit before apply | Passed | None known in backend path |
| Unsaved protection | Implemented | `unsaved_paths` apply request | Passed | Frontend must keep dirty state accurate |
| Checkpoint/undo | Implemented | Hash-aware restore and repeated undo | Passed | Pending proposal registry is in memory |
| Conversation persistence | Implemented | SQLite close/reopen test | Passed | Rich history picker UI remains basic |
| Live GPT-OSS | Implemented | One synthetic structured proposal | Passed: `openai/gpt-oss-20b`, 1 call, 240 input tokens, 403 output tokens, 643 total, 17,960.7 ms, pending change, not applied | Limited live quota; no live mutation |
| Electron startup | Implemented | Rebuilt `npm.cmd run desktop` | Backend health HTTP 200 | Full native dialog/editor workflow remains manual |

## Test results

- Backend: `39 passed`, with existing Starlette/LangGraph/Windows subprocess cleanup warnings.
- Frontend: `3 passed`.
- TypeScript: passed.
- Production build: passed; Vite reports the existing bundle-size advisory.
- `pip check`: no broken requirements.
- Branch: `aniruddh`.

## Launch

```powershell
cd D:\ai_agents\frontend\mantis
npm.cmd run desktop
```

## Remaining work

Durable pending edit-task recovery, a richer visible conversation history picker, streaming/cancellation, approved test execution, and the complete native desktop click-through test remain for later validation or phases. The implementation is ready for review/merge as an approval-based Edit Mode foundation, but the complete M4 desktop acceptance suite is not claimed fully passed until manually exercised in Electron.
