# Regression Test Plan for Future Integration

This plan is a handover checklist, not a claim that tests passed. No tests were executed during this read-only comparison.

## Baseline to capture before integration

- Confirm branch remains `aniruddh` and record `git status --short --branch`.
- Run the existing backend suite, frontend suite, TypeScript check, production build, and the known Windows browser terminal E2E separately.
- Record Python 3.12.10, Node/npm versions, dependency lock state, and whether PostgreSQL is absent.
- Confirm default startup uses local/SQLite services and that `/health`, development health, model status, and frontend runtime status work without a live LLM call.

## Backend API lifecycle

1. Create the app with the existing test gateway and local persistence.
2. Open a trusted/authorized workspace and verify workspace ID/file listing.
3. Exercise ask, plan, edit, and agent requests.
4. Poll task state until a terminal or approval state; assert no indefinite `running`/`Working` state.
5. Verify approval, rejection, undo, cancellation, clarification, and command approval.
6. Verify conversation creation, message append, list, rename/delete, and reload persistence.
7. Verify history/checkpoint persistence and conflict-safe undo.
8. Verify all errors have normalized code/status and no secrets in response bodies.

## Agent recovery and synchronization

- Simulate worker exception and assert task becomes `failed` with a durable error.
- Simulate cancellation during a model/tool wait and assert final `cancelled` state.
- Restart the backend with pending plan, pending approval, awaiting-user, failed, completed, and cancelled tasks; assert each restores according to the documented state machine.
- Simulate unavailable workspace after restart; assert a deterministic failed state rather than perpetual Working.
- Verify duplicate polling does not duplicate work and task IDs remain stable.
- Verify supervisor/worker/run-store state is not overwritten by an older task-store adapter.

## Mock provider and provider independence

- Run all agent logic with the existing mock provider and no network access.
- Return normalized completion, streaming, tool-call, structured-output, usage, cached-usage, and error fixtures from the mock.
- Verify memory extraction is skipped or handled deterministically when structured output is unsupported.
- Verify provider selection can change in configuration without changing workflow/workspace/edit/terminal code.
- Assert Groq remains the configured default but no service imports Groq-specific response classes.
- Assert provider keys never occur in logs, React state, conversation records, task records, memory files, or error strings.

## Code-index tests

- Index an authorized workspace containing Python, TypeScript, Markdown, and binary/sensitive files.
- Verify full refresh, incremental save/create/rename/delete, FTS search, symbol lookup, context chunks, and redaction.
- Verify malformed Python does not abort the whole index.
- Verify index corruption or SQLite lock does not block file open/save or agent fallback search.
- Verify empty/unindexed workspace status and bounded result limits.
- Compare local index results with a mock adapter contract; PostgreSQL parity is a separate optional suite.

## Memory tests

- Read missing and existing `.mantis/memory.md` through authorized workspace APIs.
- Propose add/update/remove, approve and reject, and verify idempotent/duplicate/error behavior.
- Reject secret-bearing facts and reasons; verify redaction in diagnostics and responses.
- Verify extraction with mock structured output, malformed output, provider timeout, retry exhaustion, cancellation, and unsupported capability.
- Verify memory is not written until explicit approval.
- Verify memory/proposal persistence across restart and workspace authorization boundaries.

## PostgreSQL opt-in tests

- With default configuration and no PostgreSQL, backend starts successfully using local services.
- With explicit PostgreSQL configuration and valid test credentials, schema initialization is idempotent.
- Verify schema version/migration behavior, connection timeout, retry, rollback, and startup health.
- Verify every adapter satisfies the same contract as local services for conversations, tasks, checkpoints, history, diagnostics, memory, and index.
- Verify a database outage degrades or fails explicitly without corrupting workspace files.
- Verify credentials are supplied only through environment/secret management and never printed.

## Frontend and Windows validation

- TypeScript check and production build.
- Component tests for memory proposal loading/approval/rejection and index status/symbol quick-open.
- API error rendering for 401/403/404/409/500 and backend unavailable states.
- Browser workflow for task polling, reload/restart recovery, approval/undo, and runtime status.
- Windows startup with occupied ports, missing venv/node_modules, backend import failure, and log inspection.
- Re-run the known Windows browser terminal E2E issue and report it separately if still outstanding.

## Acceptance rule

Do not call an integration passed if only unit tests pass. Acceptance requires the complete relevant suite, backend lifecycle, crash/restart recovery, local-default startup, mock-provider coverage, frontend build, and explicit results for any known E2E limitation.

