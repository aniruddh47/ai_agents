# Mantis Phase 0.5 — Current Agent Limitations

Audit date: 2026-12-12  
Severity reflects impact on trustworthy behavior, not implementation size.

## Critical limitations

### 1. Completion is not independently verified

AgentService can mark a run completed after the loop returns without a pending approval/question or budget failure. The acceptance record remains needs_manual_verification unless a user or later workflow verifies it. A finish summary can therefore sound conclusive without a passed test, lint result, or application-side acceptance check.

Impact: users may mistake a model assertion for verified behavior.

### 2. Workspace Agent mode does not replay conversation history

Conversation messages are persisted and a conversation_id is attached to tasks, but the workspace Agent submission does not send prior_messages and AgentService does not load the conversation into initial AgentLoop messages.

Impact: follow-ups such as “continue,” “why did you change this,” and “fix the remaining errors” can lose prior conversational context.

### 3. Durable isolated runs lose the code index service

AgentService._run_loop creates a new AgentLoop for the isolated run workspace without passing code_index. The worker path also constructs an AgentLoop without CodeIndexService. Dynamic search in these runs falls back to bounded WorkspaceService search.

Impact: the newly integrated index is available to some direct/context/API paths but not consistently to durable Agent mode.

## High limitations

### 4. Approved memory is opt-in and not relevance-filtered

ContextService reads memory only for an explicit @memory reference. The frontend workspace Agent path defaults to @workspace and does not attach @memory. When included, the bounded memory file is inserted as a whole rather than selecting relevant facts.

Impact: normal workspace tasks can miss approved memory; explicit memory can include irrelevant facts.

### 5. Symbol search is not an AgentLoop capability

The index stores symbols and exposes an API/UI lookup, but TOOL_SCHEMAS has no symbol-search function. Model-driven exploration can use search_code text search, which is not equivalent to symbol lookup.

Impact: “find class/function” behavior depends on lexical search or UI use, not a unified agent tool.

### 6. Retrieval is lexical and query-sensitive

CodeIndexService uses tokenized SQLite FTS with AND semantics and limited stop-word removal. There is no semantic retrieval or common ranking across code, symbols, memory, and conversation.

Impact: relevant context can be missed when vocabulary differs.

### 7. Verification is optional and approval-driven

The model may request run_command, but the application does not automatically run the project’s acceptance tests after edits. Command execution also pauses for approval.

Impact: safe behavior is preserved, but an unattended “fix and prove” loop is not guaranteed.

## Medium limitations

### 8. Direct Ask/Plan cannot dynamically inspect a workspace

DevelopmentAgent uses a one-call graph and has no tools. Workspace question mode uses AgentLoop read-only tools, creating different behavior for seemingly similar Ask requests.

### 9. Multi-step plan is generic

The fixed plan is lifecycle scaffolding rather than a plan derived from the repository, symbols, acceptance criteria, or test inventory.

### 10. Follow-up semantics are not explicit

Natural-language commands such as undo, continue, try again, and only change the UI depend on routing and model interpretation. There is no complete intent schema for these operations.

### 11. Model capability differences are surfaced only at gateway boundaries

The gateway validates selected profile/provider compatibility, but agent behavior still assumes that a selected compatible model can use the requested tool/structured-output path. Provider adapters and capability detection remain the correct future extension point.

### 12. Temporary mock evaluation leaves SQLite file handles on Windows

The audit-only inline lifecycle probe showed Windows can retain a temporary SQLite file handle when a direct connection is not explicitly closed. This was confined to the temporary evaluation process and did not affect the repository. Existing tests passed. It is a test-harness hygiene note, not a production finding.

## What is not a limitation

- Rejected and deleted memory facts were not retrieved in the isolated lifecycle check.
- Secret-like memory proposals are rejected/redacted.
- Workspace boundaries, file protections, approvals, checkpoints, and provider fallback policy remain deterministic safeguards.
- The new services are provider-neutral at the agent/business-logic layer.

## Readiness statement

The current implementation is suitable for supervised development-agent use with manual review. It is not ready to claim autonomous, evidence-proven task completion or uniform context retrieval across all modes.
