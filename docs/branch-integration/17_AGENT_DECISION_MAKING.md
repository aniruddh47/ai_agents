# Mantis Phase 0.5 — Agent Decision Making

Audit date: 2026-12-12  
Scope: current dirty working tree on branch aniruddh

## Decision pipeline

The current request path has four different decision layers:

1. The frontend chooses direct chat or workspace Agent submission based on whether a workspace is open.
2. IntentRouter applies deterministic regular expressions for chat, questions, edits, multi-step work, and unsafe/ambiguous requests. It only calls the model classifier when no earlier rule decides and use_model is enabled.
3. AgentService applies fixed lifecycle decisions: chat completes with a fixed response, ambiguous requests wait for clarification, and multi-step requests receive a fixed three-step plan before approval.
4. AgentLoop delegates tool selection, file investigation, edits, command requests, and final summary to the model within hard budgets and approval gates.

This is a hybrid architecture. Not every decision is model-generated, and not every model statement is verified by the application.

## What the model decides

In the tool-capable AgentLoop, the provider can decide:

- whether to list files, search, read a file, inspect Git, or ask the user;
- which query/path to use;
- whether to stage an edit or create a file when write mode is enabled;
- whether a command is needed and which allowlisted command to request;
- whether to call finish and what summary to return;
- how to interpret retrieved project text and user instructions.

The model cannot bypass WorkspaceService authorization, sensitive-file protections, command approval, edit approval, schema validation, or ModelGateway provider policy.

## What the application decides deterministically

- workspace root authorization and path safety;
- sensitive file and secret redaction;
- Git ignore and index exclusion behavior;
- FTS query tokenization and index lookup;
- symbol extraction and symbol API responses;
- intent regex matches that precede model classification;
- mode routing and API compatibility;
- command allowlist and explicit approval;
- edit staging, original-hash validation, diff/undo/checkpoint behavior;
- conversation persistence and task/run persistence;
- step, token, wall-time, tool-call, and repeated-failure budgets;
- provider selection, fallback policy, capability checks, and normalized errors.

## Bug-investigation loop

The AgentLoop can perform an evidence loop when the model chooses to do so:

1. list/search/read to gather evidence;
2. stage a bounded edit;
3. request an allowlisted validation command;
4. pause for explicit command approval;
5. receive exit code/stdout/stderr as continuation data;
6. retry or revise if the model reacts to the tool result;
7. finish with a summary.

This is a capability, not an enforced workflow. The application does not require a read-before-edit sequence, does not automatically run tests after every edit, and does not independently verify a finish summary.

## Follow-up instruction behavior

| Follow-up | Current behavior |
|---|---|
| Continue | May be treated as an explicit small work request by the router; it is not a universal resume semantic |
| Try again | Model may retry after a tool result or user continuation; no dedicated retry intent contract |
| Undo that | Routed through the edit/approval and checkpoint mechanisms only if the request reaches the relevant endpoint; no universal natural-language undo interpreter |
| Only change the UI | Model can honor it if it correctly interprets scope; intake allowed_scope can constrain, but no universal UI-only validator was found |
| Keep existing functionality | System prompt instructs preservation; no automatic regression proof |
| Why did you change this? | Direct chat can use prior messages; workspace Agent history is not injected into the next model request |
| Fix remaining errors | Model can inspect tool/test errors and retry; no guaranteed error inventory is supplied |
| Do not modify any files | Ask/question path is read-only; AgentLoop allow_edits must be false for enforcement, not merely natural-language compliance |
| Check whether everything works | Model may request a command; completion can still occur without an approved verification result |

## Plan behavior

The multi-step plan is currently fixed:

1. inspect relevant files and project conventions;
2. make the smallest approved change;
3. validate the proposed result and report remaining checks.

It is useful as a lifecycle checkpoint, but it is not an evidence-derived plan and does not enumerate actual files, symbols, tests, or acceptance criteria until the model later investigates.

## Completion semantics

AgentService marks a run completed when AgentLoop returns without a pending command/question, budget failure, provider retry, or change set requiring approval. The acceptance_record begins as needs_manual_verification. Current _store_result does not promote that record based on an independently observed test result.

Therefore “completed” means the agent workflow reached a terminal result, not that all acceptance criteria were objectively proven. This is an architecture limitation.

## Model versus architecture

Model-dependent:

- quality of intent interpretation when regex rules do not decide;
- choice of search terms and files;
- whether it asks for clarification;
- quality of edits and diagnosis;
- whether it uses available tools;
- whether it responds correctly to test failures;
- quality of final explanation.

Architecture-dependent:

- memory and index default omission;
- missing symbol-search tool;
- isolated run losing CodeIndexService;
- workspace conversation not being replayed into AgentLoop;
- lack of independent completion verifier;
- fixed multi-step plan and hardcoded chat responses;
- no semantic cross-source relevance layer.

## Provider independence

AgentLoop and ContextService use ModelGateway contracts and do not import Groq-specific provider code. Tool selection, retrieval, edits, and lifecycle logic are provider-neutral. Provider-specific limitations remain isolated in the existing gateway/catalog/adapters layer, consistent with the multi-provider architecture document.
