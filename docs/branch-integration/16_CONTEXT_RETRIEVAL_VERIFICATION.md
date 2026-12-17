# Mantis Phase 0.5 — Context Retrieval Verification

Audit date: 2026-12-12  
Method: source inspection, existing focused tests, and isolated mock-provider evaluation

## Executive result

Context retrieval is partially connected. Indexed chunks and approved memory are demonstrably capable of reaching ModelGateway, but both are opt-in in important paths. Symbol search exists as an API/UI capability and is not a first-class AgentLoop tool. Relevance is mostly deterministic selection plus SQLite FTS token matching; there is no unified semantic ranker for files, symbols, memory, and conversation history.

## Verification matrix

| Capability | Verification | Current result |
|---|---|---|
| Workspace-specific index | CodeIndexService stores a workspace hash and refreshes through WorkspaceService | PASS |
| File discovery and exclusions | WorkspaceService authorization, ignore rules and sensitive-file checks remain authoritative | PASS |
| Incremental refresh | Content hashes update changed files and remove missing paths | PASS |
| Indexed code in direct context | ContextService adds INDEXED CODE when query is non-empty and refs contain @workspace or @index | PASS, conditional |
| Indexed code in mock gateway request | MockProvider trace contained app.py chunk and approved memory | PASS |
| Symbol extraction | Python class/function extraction produced BillingService and calculate in mock workspace | PASS |
| Symbol API/UI lookup | GET index/symbols and frontend Quick Open path use CodeIndexService.symbols | PASS, UI/API |
| Agent dynamic symbol search | No symbol-search tool is in TOOL_SCHEMAS; search_code uses text/index search | GAP |
| Approved memory retrieval | @memory causes .mantis/memory.md to be read and inserted | PASS, explicit reference |
| Normal workspace memory retrieval | startAgent sends selected refs or @workspace, not @memory | GAP |
| Rejected memory exclusion | Rejected proposals are not written to memory.md and were absent in isolated lifecycle trace | PASS |
| Deleted memory exclusion | Approved remove proposal removes the entry and it was absent in isolated lifecycle trace | PASS |
| Irrelevant memory exclusion | No semantic per-fact relevance filter; @memory injects the bounded memory file | GAP |
| Sensitive memory exclusion | redact_secrets blocks sensitive fact/reason values at proposal time | PASS |
| Conversation affects direct chat | prior_messages are passed into direct Ask/Plan requests | PASS |
| Conversation affects workspace Agent | conversation_id is stored and listed, but prior messages are not loaded into AgentLoop | GAP |

## Retrieval gates in current code

ContextService.build_context includes:

1. project rules when present;
2. memory only when context_refs contains @memory;
3. current file and selection when authorized;
4. terminal output only with @terminal;
5. repository map only with @workspace;
6. indexed chunks only with a query and @workspace or @index;
7. explicit authorized @file references.

The context is redacted and clipped before being passed onward. This is safe bounded assembly, but not automatic relevance reasoning.

## Relevance determination

Current relevance is determined by several separate mechanisms:

- The frontend chooses active file, selection, and user-attached file references.
- ContextService applies explicit reference gates.
- CodeIndexService tokenizes the query, removes a small stop-word set, and uses SQLite FTS with AND between terms.
- The model can choose search_code, read_file, list_files, git_diff, and git_log during AgentLoop execution.
- The API intent router uses deterministic regular expressions before any model classifier.

There is no shared relevance object or ranking contract across code chunks, symbol rows, memory facts, and conversation messages. No embedding or semantic retrieval layer was found.

## Mode comparison

| Mode/path | Initial context | Dynamic context | History | Main limitation |
|---|---|---|---|---|
| Direct Ask, no workspace | current file/selection/explicit refs; prior_messages | none; DevelopmentAgent is one gateway call | yes, up to bounded history | cannot investigate with tools |
| Direct Plan, no workspace | same DevelopmentAgent path | none | yes, up to bounded history | plan is model output, not tool-backed |
| Workspace Ask question | ContextService plus read-only AgentLoop tools | list/search/read/git tools | workspace conversation not injected | index only if initial refs/query connect; no memory default |
| Workspace Edit | ContextService plus write-capable AgentLoop | search/read/edit and approval-gated commands | no prior conversation injection | no automatic verifier |
| Workspace Agent | intake/repository brief plus AgentLoop | model-selected tools and approvals | conversation_id for persistence/listing, not prompt history | isolated worker loop is created without CodeIndexService |
| Workspace Plan/multi-step | fixed three-line plan before approval, then AgentLoop | after plan approval | same AgentLoop limitation | plan is not generated from retrieved evidence |

## Independent context requests

AgentLoop can independently request additional context through model-selected tools. DevelopmentAgent Ask/Plan cannot. The dynamic AgentLoop path can read files and search code, but the isolated durable run created in AgentService._run_loop does not receive the CodeIndexService instance. In that path search_code falls back to bounded WorkspaceService search.

## Actual test evidence

The focused current-tree suite passed 57 tests:

    tests/unit/test_code_index_service.py
    tests/unit/test_memory_service.py
    tests/integration/test_index_memory_integration.py
    tests/unit/test_agent_loop.py
    tests/unit/test_intent_router.py
    tests/unit/test_gateway.py

Result: 57 passed, 18 warnings in 6.26 seconds. This confirms endpoint/index/memory and mock gateway contracts, but it does not eliminate the wiring gaps above.

## Verification verdict

The integrated services are real and tested. The agent's default behavior is not yet “retrieve all relevant project knowledge automatically.” The strongest confirmed limitation is that UI workspace tasks omit @memory and durable Agent runs omit the index service. These are application wiring limitations, not merely model quality issues.
