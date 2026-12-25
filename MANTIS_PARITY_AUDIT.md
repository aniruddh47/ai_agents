# Mantis parity audit

Audit date: 2026-12-23

This is an observable-behaviour audit against the coding-agent experience users
expect from Codex and Claude Code. It does not claim access to, or reproduce,
their private implementation. “Working” means the capability exists in the
current Mantis code and has a corresponding test or bounded API path.

## Current capability matrix

| Area | Current state | Gap before parity |
|---|---|---|
| Ask | Working | Streaming and in-flight cancellation are not uniform across providers. |
| Auto routing | Working | Needs more semantic routing cases and live provider-routing smoke tests. |
| Plan | Working with approval/revision | Plan steps are still generic scaffolding in many requests; target structure and acceptance criteria should be repository-derived. |
| Edit | Working with multi-file proposal, diff, approval, reject, delete and undo | Needs richer hunk-level review and a single durable edit/run ledger. |
| Agent | Working as a supervised plan/inspect/propose/approval workflow | No complete observe → test → correct loop; completion is not always machine-verified. |
| Conversation memory | Persisted history exists and normal chat sends bounded history | Agent execution, memory retrieval and long conversations need one shared context contract. |
| New chat/history | Backend persistence and VS Code history picker exist | No first-class in-panel history browser, search, rename/delete UX, or compact conversation summaries. |
| Context/token optimization | Bounded retrieval, deduplication, clipping, output compression and metrics exist | Selection provenance, symbol-aware ranking and memory relevance are incomplete; the UI context number is intentionally unavailable. |
| Attachments | Active file/selection attachment works | Arbitrary file, image and multi-file attachment workflows are incomplete. |
| Provider/model identity | Response metadata and provider labels exist; Groq/Anthropic adapters exist | Every short-circuit/hardcoded response and every provider path must expose authoritative source/model metadata. |
| Usage | Persistent token/cost ledger and provider rate-limit headers exist | Standard Anthropic/Groq API keys do not expose account credit balance; exact monthly quota cannot be invented. UI should clearly distinguish ledger estimates from provider-reported limits. |
| Workspace | Workspace-relative security and automatic active-folder registration exist | Multi-root workspace semantics and cross-window workspace state need stronger coverage. |
| Terminal/tools | User terminal and approval-gated bounded development tools exist | Multiple sessions, resize, richer tool registry and stronger OS sandboxing are incomplete. |
| Verification | Test explorer, runners and command approvals exist | Agent does not consistently select, run and interpret acceptance tests after edits. |
| Recovery | Durable conversations, plans, executions and task state exist | Semantic resume and bounded corrective retries need a single persisted state machine. |
| Git | Status, diff, stage/unstage and history services exist | Commit, branch switching, fetch/pull/push and complete review UX are incomplete. |
| Diagnostics/debugging | Backend services and bounded debugger paths exist | Full Problems/LSP/debugger UX and agent-driven diagnostic evidence are incomplete. |

## Verified during this audit

- Backend planning tests: 38 passed.
- Backend execution/controlled-tool tests: 20 passed.
- Full backend suite after compatibility fixes: 506 passed.
- VS Code extension typecheck/build: passed.
- VS Code extension tests: 28 passed.
- A planner regression was fixed so prose such as `website/app` is not treated as
  an existing file path.
- A runtime compatibility regression was fixed so Extension Host test doubles
  without `configuration.inspect()` do not crash backend startup.

## Required parity order

1. Make one shared context bundle power Ask, Plan, Edit and Agent, with source,
   path, conversation, memory and token-budget provenance.
2. Make Agent execution evidence-driven: inspect, edit proposal, approved test,
   observed result, bounded correction, and machine-recorded completion state.
3. Add first-class follow-up commands: continue, retry, undo, explain change,
   verify, scope-only and read-only.
4. Add streaming/cancellation and consistent provider/model metadata to every
   response, including deterministic short-circuit responses.
5. Finish attachment, history, diagnostics, Git and terminal UX gaps.
6. Add parity scenarios that test real user journeys rather than isolated API
   endpoints.

Mantis should not claim full Codex/Claude Code parity until these acceptance
 scenarios pass in both live-provider and offline-test environments.
