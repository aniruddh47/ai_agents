# Mantis Phase 0.5 — Behaviour Improvement Priorities

Audit date: 2026-12-12  
Constraint: recommendations only; no production code or prompts were changed during this audit.

## Priority 0 — make completion evidence authoritative

Add an application-side verification contract. Acceptance criteria should map to approved commands or deterministic checks. A run should distinguish:

- model_finished;
- awaiting_approval;
- verification_pending;
- verification_passed;
- verification_failed;
- completed_with_unverified_claim.

Only observed command/tool results should promote verification status. Preserve manual approval and never infer test success from the model’s prose.

Provider-neutral requirement: expose verification state to every provider through the same internal run contract.

## Priority 1 — make context retrieval consistent

Create one context orchestration service used by direct chat, Edit, Plan, and Agent paths. It should accept workspace, task, mode, conversation, explicit refs, and policy, then return a provenance-tagged context bundle.

The bundle should include selected code chunks, symbol rows, approved memory facts, current files, and conversation items with source labels and budgets. It should be possible to inspect why each item was selected without exposing secrets.

## Priority 2 — connect the index and symbols to durable Agent runs

Pass the authorized CodeIndexService or a run-workspace index adapter into isolated AgentLoop instances. Add a provider-neutral symbol_search tool with the same authorization and bounded-result rules as search_code.

Use the current index only when fresh for the run workspace; otherwise return explicit stale/unavailable state and use bounded text search.

## Priority 3 — retrieve memory by relevance and policy

Keep memory approval separate from retrieval. Add per-fact identifiers, timestamps, scope, and invalidation metadata. Retrieve approved facts using deterministic lexical matching first, with an optional future semantic adapter behind a generic interface.

Never send pending/rejected/deleted facts. Keep explicit user controls for “use memory” and “ignore memory.” Do not let retrieved memory override system or permission policy.

## Priority 4 — make follow-ups first-class

Normalize follow-up intents into an internal command schema:

- continue/resume;
- retry;
- undo/revert;
- explain prior change;
- scope-only/UI-only;
- preserve behavior;
- verify;
- no-write/read-only.

Route these commands using persisted run/conversation state, not only regex or model interpretation. Retain provider independence by making the schema part of the application contract.

## Priority 5 — implement evidence-driven investigation

Give the loop an explicit investigation phase with a bounded evidence ledger:

1. hypothesis;
2. files/symbols inspected;
3. reproduction or test command;
4. observed failure;
5. change;
6. re-run result;
7. unresolved items.

The model can propose the next step, but the application records actual tool results and blocks unsupported claims.

## Priority 6 — improve relevance without sending the repository

Introduce a bounded retrieval interface with capability-aware providers:

- lexical index;
- symbol index;
- optional semantic index;
- approved memory;
- conversation summary.

Use deduplication, source provenance, recency, path scope, and token budgets. Keep redaction before gateway submission. Do not make embeddings or external vector services mandatory for SQLite-default operation.

## Priority 7 — preserve multi-provider compatibility

Extend only the generic ModelGateway contracts for:

- tool calling;
- streaming;
- structured outputs;
- multimodal inputs;
- token/cached-token accounting;
- cost tracking;
- context limits;
- cancellation;
- retry/error normalization;
- capability detection.

Do not put provider names in retrieval, memory, workflow, workspace, or frontend business logic. Keep fallback disabled by default and require explicit policy for cross-provider data sharing.

## Suggested delivery order

1. verification state and acceptance evidence;
2. shared context orchestration and provenance;
3. durable-run index/symbol wiring;
4. memory retrieval policy and relevance;
5. persisted follow-up command schema;
6. evidence ledger and retry loop;
7. semantic retrieval as an optional adapter;
8. provider capability expansion and compatibility tests.

## Regression requirements

Every change should add offline tests for:

- exact gateway messages after redaction;
- context provenance and token clipping;
- index freshness and deleted files;
- symbol lookup in AgentLoop;
- approved/rejected/deleted memory;
- workspace isolation;
- follow-up behavior;
- command approval and failure retry;
- completion blocked until objective verification;
- MockProvider, future Anthropic/OpenAI-shaped adapters, and unsupported capability paths.

## No changes made in this audit

This report is an implementation priority list only. The audit created reports and a sanitized archive; it did not alter production code, system prompts, provider settings, branches, commits, or API behavior.
