# Recommended Integration Plan

## Decision

Recommended approach: **Hybrid integration with manual adaptation**.

Do not perform a complete merge of `5e5a5d0` into the current dirty `aniruddh` worktree. The commit is a direct child of the current committed HEAD, so Git history is simple, but the target bundle changes the default persistence backend and overlaps the current stabilization work in 16 critical files. A mechanical merge would hide logical regressions behind a clean textual result.

## Evaluation of available approaches

| Approach | Assessment |
|---|---|
| A. Complete Git merge | Not recommended. It would import PostgreSQL-enabled defaults and an older agent task state model into a dirty recovery implementation. |
| B. Selective cherry-pick | Not recommended as the first move. The source is one large coupled commit; selecting the commit still imports all coupling. Individual later extraction can use the hash for reference, but no cherry-pick should be executed without a clean backup. |
| C. Manual feature integration | Safe for the overlapping backend/frontend contracts and state machine, but slower. Required for `main.py`, `agent_service.py`, schemas, API, and UI. |
| D. Hybrid integration | Recommended. Manually adapt provider-neutral index/memory interfaces, optionally port isolated tests/docs/setup helpers, and keep PostgreSQL behind explicit configuration. |

## Per-feature decisions

| Feature | Decision | Reason |
|---|---|---|
| PostgreSQL schema/services | REQUIRES FURTHER REVIEW | Large untested persistence replacement; no migration/versioning; startup dependency |
| PostgreSQL-enabled `database.yaml` defaults | EXCLUDE | Breaks local backend startup when PostgreSQL/password is unavailable |
| Database settings loader | ADAPT TO CURRENT ARCHITECTURE | Useful only with current settings/provider/security conventions |
| Code index core | ADAPT TO CURRENT ARCHITECTURE | Useful provider-neutral capability; preserve local fallback and workspace authorization |
| PostgreSQL code-index adapter | REQUIRES FURTHER REVIEW | Add only after interface parity and optional backend are tested |
| Memory/proposal core | ADAPT TO CURRENT ARCHITECTURE | Useful workflow; define structured gateway extraction and cost/capability rules |
| Memory API routes/schemas | MANUALLY INTEGRATE | Reconcile current task/status/error contracts |
| Target `agent_task_store.py` | ALREADY IMPLEMENTED / EXCLUDE COPY | Current dirty tree has newer recovery stores and supervisor/worker changes |
| Agent loop index hook | ADAPT TO CURRENT ARCHITECTURE | Preserve current cancellation/recovery and fallback search |
| Assistant memory UI | MANUALLY INTEGRATE | Current assistant and runtime status files are dirty |
| Quick-open index UI | MANUALLY INTEGRATE | Port after endpoint contract and index lifecycle are stable |
| `psycopg[binary]` dependency | REQUIRES FURTHER REVIEW | Install impact and optionality must be decided |
| PostgreSQL setup script | MANUALLY INTEGRATE | Optional operator helper only; review secret handling |
| Target tests | CHERRY-PICK AFTER ADAPTATION | Use scenarios/assertions, but rewrite imports/fixtures against current architecture |
| Documentation | MANUALLY INTEGRATE | Update only after actual runtime policy is finalized |

## Safe dependency ordering for future implementation

1. Preserve and back up the complete current `aniruddh` working tree, including untracked recovery/provider/audit files.
2. Freeze and document the current persistence and agent-state interfaces. Do not change provider selection while doing this.
3. Extract an internal `CodeIndex` interface with local SQLite implementation and a no-op/fallback behavior.
4. Add code-index mock tests and verify search/context behavior without any LLM call.
5. Add an internal memory interface and local file/SQLite implementation. Keep proposal extraction optional and mock-gateway based.
6. Add memory API routes with current authorization, errors, task status, and provider-independent response contracts.
7. Port frontend API/types and UI incrementally after backend contract tests pass.
8. Define a persistence adapter boundary for conversations, tasks, checkpoints, history, diagnostics, memory metadata, and index data.
9. Add PostgreSQL as an explicit opt-in adapter. Keep SQLite/local mode as the default and do not initialize PostgreSQL unless selected.
10. Add schema versioning, migration, backup, connection timeout, retry, cancellation, and health diagnostics.
11. Re-run the full backend/frontend/typecheck/build suite plus crash/restart and Windows startup tests.
12. Update operator documentation and only then decide whether any isolated source commit is suitable for cherry-pick.

## Provider-independent requirements

The code-index and memory services must depend on the internal gateway contract, not Groq or GPT-OSS response types. Model-assisted memory extraction should use a normalized structured-output request with capability detection, bounded context, token/cost accounting, timeout, retry policy, cancellation, and normalized provider errors. A mock provider must verify the workflow with zero live API calls.

## Backup and rollback strategy for the later implementation

- Create an immutable Git reference or patch/archive of the current `aniruddh` commit and separately archive the entire dirty worktree, including untracked files. Do this only when the developer authorizes the backup method; it was not performed in this read-only task.
- Export any local SQLite databases used by current Mantis recovery/history/conversation services before changing persistence.
- Keep PostgreSQL schema changes additive and versioned; take a database backup before each migration.
- Integrate one capability at a time behind a configuration flag and run the regression plan after each step.
- Roll back by disabling the new capability and restoring the prior service adapter/configuration, not by deleting user workspace files.

## Stop conditions

Stop integration and reassess if any of these occur: backend cannot start with default local settings; an existing task changes status unexpectedly after restart; current approval/undo behavior changes; any provider key appears in logs/history/UI; index failure blocks ordinary file operations; or a PostgreSQL failure affects SQLite/local mode.

