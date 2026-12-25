# Mantis Phase 0.5 — Hardcoded Versus LLM Behavior

Audit date: 2026-12-12

## Behavior inventory

| Area | Current source of behavior | Evidence/location | Audit judgment |
|---|---|---|---|
| Greeting response | fixed application text | backend/api/development.py, chat route and _chat_greeting | deterministic |
| Workspace-required response | fixed application text | backend/api/development.py, chat route | deterministic |
| Unsupported chat edit/agent mode | fixed HTTP 501 response | backend/api/development.py | deterministic |
| Intent routing | regex first, model only when unresolved | backend/agents/development/router.py | hybrid |
| Ambiguous clarification | fixed question/options for rule matches and classifier failure | router.py | deterministic fallback |
| Multi-step plan | fixed three-line plan | backend/services/agent_service.py, _plan_for | deterministic |
| File and symbol indexing | local parser/regex/SQLite | backend/services/code_index_service.py | deterministic |
| Context inclusion | explicit refs, current file, selection, query gates | backend/services/context_service.py | deterministic |
| Memory approval and deletion | API/service state machine | backend/services/memory_service.py | deterministic |
| Memory extraction proposal | model JSON request, then schema/secret/duplicate validation | memory_service.py extract/propose | model proposal plus deterministic gate |
| File relevance in direct context | user refs and FTS query | ContextService and CodeIndexService | deterministic/lexical |
| File relevance during AgentLoop | model chooses search/read tools | backend/services/agent_loop.py | model-generated |
| Symbol relevance during AgentLoop | no symbol tool; model can use text search only | AgentLoop TOOL_SCHEMAS and search_code | unavailable as a distinct decision |
| Edit content | model-generated proposed content | AgentLoop/EditService/DevelopmentAgent | model-generated, deterministic validation |
| Command need | model request subject to allowlist and approval | AgentLoop command path | model request, deterministic gate |
| Test choice | model may request an allowlisted command | AgentLoop | model-generated, not required |
| Test success | exit code/tool output | command service result | deterministic evidence when command actually runs |
| Final completion | lifecycle accepts loop result/finish | AgentService._store_result | fixed state transition, weak verification |
| Provider/model selection | settings/catalog/profile checks | ModelGateway | deterministic configuration |
| Provider fallback | disabled in agent/edit paths | allow_fallback=False | deterministic policy |
| Conversation persistence | SQLite append/load/list | ConversationService/frontend store | deterministic persistence |
| Conversation influence in workspace Agent | not replayed into initial messages | UnifiedAssistantPanel and AgentService | absent in this path |

## Hardcoded provider-facing strings

The current UI and configuration still expose the configured Groq/GPT-OSS identity where expected by the existing product. The multi-provider architecture report already records these as current limitations. The newly integrated indexing, memory, and context logic do not import Groq or GPT-OSS and call ModelGateway only through generic interfaces.

## Deterministic operations that do not need an LLM

The application correctly performs these without asking the model:

- path authorization and sensitive-file rejection;
- file discovery, ignore filtering, size limits, and symlink/junction protections;
- symbol extraction;
- FTS search;
- memory duplicate/secret/approval checks;
- redaction and clipping;
- diff validation, original hash checks, staging, approval, rejection, undo/checkpoint handling;
- command allowlist and process approval;
- task/run state persistence;
- provider capability and fallback checks.

## Operations currently left to the LLM

The model is still asked to perform or decide:

- intent interpretation outside deterministic regex matches;
- relevance query formulation;
- file/symbol investigation sequence;
- bug diagnosis;
- edit content and scope interpretation;
- whether and how to validate;
- final claim of completion;
- memory fact extraction from a task/answer/context.

The last three have the highest verification risk because they can produce plausible output without an independent application-side proof.

## Security consequence

Retrieved rules, memory, files, and tool output are marked or described as untrusted in prompts. This is necessary but not equivalent to a deterministic policy boundary. The model can still misunderstand untrusted content; permission enforcement remains the reliable boundary.

## Audit conclusion

Mantis is not “LLM-only,” and it is not “fully autonomous.” It is a deterministic safety shell around model-selected reasoning and tools. The main false-positive risk is presenting a terminal model summary as proof of completion when the acceptance record still says manual verification is needed.
