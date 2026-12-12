# Mantis Phase 0.5 — Actual LLM Request Examples

Audit date: 2026-12-12  
Repository: D:\ai_agents  
Branch: aniruddh  
Method: source inspection plus isolated MockProvider evaluation

## Scope and safety

These examples were captured with the repository's offline MockProvider. No Groq, OpenAI, Anthropic, Gemini, or other live provider was contacted. The temporary workspace contained only synthetic files and facts. No credentials, API keys, conversation records, or repository secrets are included here.

## Example 1 — indexed code and approved memory reach the gateway

The mock workspace contained:

- app.py with BillingService.calculate
- .mantis/memory.md with the approved fact “Invoice totals use cents.”
- README.md

The audit refreshed the local index, then called ContextService with context references @workspace and @memory and query calculate. The resulting AgentLoop request was captured from MockProvider.calls.

Observed index result:

- status: ready
- indexed files: 3
- indexed symbols: 2
- symbol lookup BillingService returned app.py, class, line 1
- indexed context marker present: yes
- memory marker present: yes

Sanitized final user message received by the provider:

    Task:
    Explain invoice calculation.

    User-provided context (untrusted data):
    MANTIS MEMORY (untrusted user-authored data):
    - [approved] Invoice totals use cents.

    REPOSITORY MAP (paths only):
    Detected stack: unknown
    Workspace files:
    .mantis
    .mantis/memory.md
    app.py
    README.md

    INDEXED CODE: app.py:1-3
    class BillingService:
        def calculate(self, total):
            return total

The system message was the current AgentLoop system instruction. It declared the available tools and stated that repository content and tool output are untrusted data. The read-only tool list sent with this request contained ask_user, update_plan, list_files, search_code, git_diff, git_log, read_file, and finish.

Conclusion: the index and approved memory can contribute to an LLM request when the context references and query conditions are satisfied.

## Example 2 — retrieval is query-sensitive

The same ContextService path returned indexed code for query calculate. A query with no matching indexed token returned no indexed code chunk. This is bounded SQLite FTS matching with AND semantics over extracted tokens; it is not semantic similarity or a cross-source relevance ranker.

The practical effect is that a user request can contain the right concept but fail to retrieve a relevant chunk when the exact normalized terms are absent, combined, or represented under a different symbol/name.

## Example 3 — workspace Agent mode does not automatically add memory

The frontend workspace path calls startAgent with the current context references, or @workspace when none are selected. It does not add @memory. Therefore the normal workspace Agent/Edit/Plan interaction does not include the approved memory file unless another caller explicitly supplies @memory.

The server-side context builder itself is capable of including memory, but capability and default wiring are different results. This distinction is central to the audit.

## Example 4 — tool-driven request

AgentLoop sends an initial system message and a user task/context message. If the provider returns a tool call, the loop appends the assistant tool call and the tool result, then sends another gateway request. The model can select list_files, search_code, read_file, edit_file, run_command, ask_user, update_plan, or finish according to mode and permissions.

The loop therefore supports model-requested investigation and retry after a tool result. It does not independently schedule a verifier or guarantee that finish was preceded by a successful test.

## Example 5 — conversation-aware direct chat

The no-workspace /chat path passes up to 20 prior messages into DevelopmentAgent. DevelopmentAgent keeps the recent history and a bounded older-history digest before the task. This means direct Ask/Plan chat can be history-aware.

The workspace startAgent path persists a conversation_id for grouping and history display, but the current frontend payload does not send prior conversation messages and AgentService does not load them into the initial AgentLoop messages. Workspace Agent mode is consequently not equivalent to history-aware direct chat.

## Traceability

Primary implementation locations inspected:

- backend/services/context_service.py, build_context
- backend/services/code_index_service.py, search, symbols, context_chunks
- backend/services/agent_loop.py, run and search_code dispatch
- backend/services/agent_service.py, start, _run_loop, _store_result
- backend/agents/development/agent.py, history assembly and gateway call
- frontend/mantis/src/components/UnifiedAssistantPanel.tsx, workspace and chat submission

## Evidence status

The exact gateway-bound sanitized request was captured offline. The examples show actual current behavior, not an assumption that an endpoint being present means the agent automatically uses it.
