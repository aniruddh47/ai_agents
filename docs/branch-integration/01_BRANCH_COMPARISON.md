# Mantis Branch Comparison

## Scope and safety boundary

This is a read-only comparison performed from the existing `aniruddh` worktree. No merge, pull, cherry-pick, rebase, reset, clean, restore, stash, branch switch, commit, push, or application-source edit was performed. The only intended new files from this task are the nine reports in this directory and the sanitized ZIP at the repository root.

The requested source name was `shahrukh`/`skdevs`. No `origin/shahrukh` ref exists in the repository. The available matching remote ref is `origin/skDevs`, so this report compares `HEAD` with `origin/skDevs` and records that assumption explicitly. `git fetch origin` was attempted but failed before updating remote metadata with `error: cannot open '.git/FETCH_HEAD': Permission denied`; therefore remote-ref freshness could not be refreshed in this environment.

## Repository baseline

| Item | Observed value |
|---|---|
| Current branch | `aniruddh` |
| Current HEAD | `cde1210` — `feat: add unified assistant panel with conversation management and chat commands` |
| `origin/aniruddh` | `cde1210` (local ref) |
| Comparison ref | `origin/skDevs` |
| Comparison commit | `5e5a5d0` — `New feature added or integrated the pgAdmin` |
| Requested `origin/shahrukh` | Not present |
| Remote URL | `https://github.com/aniruddh47/ai_agents.git` (no credentials exposed) |
| Working tree | Dirty: existing tracked changes, deletions, generated artifacts, and untracked implementation/audit files |

The dirty worktree is materially larger than the committed `aniruddh` baseline. It includes provider adapters and mock-provider work, durable task/run state, recovery isolation, startup changes, frontend runtime-status work, multi-provider architecture documentation, and audit reports. Those changes were not treated as part of either commit and must be preserved for any later integration.

## Branch topology

The common ancestor is:

`cde1210c3fddb543ce1dba7dc43df62f73c399f6`

That commit is also the current `HEAD`. The branches are not independently divergent in the available refs: `origin/skDevs` is one commit ahead of `HEAD`.

| Relationship | Count |
|---|---:|
| Commits unique to `aniruddh` (`origin/skDevs..HEAD`) | 0 |
| Commits unique to `origin/skDevs` (`HEAD..origin/skDevs`) | 1 |
| Ahead/behind (`HEAD` relative to `origin/skDevs`) | 0 ahead / 1 behind |
| Equivalent commits omitted by cherry-pick comparison | 0 |

The only source-side commit is `5e5a5d0`. A normal two-commit merge would have no textual divergence at the committed-branch level because the target is a direct descendant, but that does not make it safe against the current dirty worktree: 16 of the 36 changed paths overlap existing dirty paths.

## Committed file delta

`git diff --stat HEAD...origin/skDevs` reports 36 files changed, 3,429 insertions, and 82 deletions. The delta has no committed-side deletions or renames. It consists of:

- PostgreSQL configuration, connection/schema initialization, and service implementations.
- A persistent local code index and a PostgreSQL code-index variant.
- Project memory and approval proposals, including model-assisted extraction.
- Agent task-store integration and wiring changes.
- New memory/code-index API schemas and endpoints.
- Frontend code-index and memory API/UI additions.
- PostgreSQL setup/startup support and a `psycopg[binary]` dependency.
- Unit and integration tests for the new functionality.

The complete per-file accounting is in `03_FILE_DIFFERENCES.csv`.

## Working-tree protection snapshot

At inspection time:

- 83 paths were modified/deleted in the tracked/staged view.
- 49 paths were untracked.
- 132 unique dirty paths were observed after combining those sets.
- 16 branch-delta paths overlapped the dirty set.

The overlap includes the most sensitive integration surfaces: `backend/api/development.py`, `backend/core/config.py`, `backend/main.py`, `backend/services/agent_loop.py`, `backend/services/agent_service.py`, the unified assistant, frontend API/types, startup script, and related tests. The deleted reports and generated Playwright artifacts are also existing user changes and were not restored.

## Fetch and merge-tree limitations

`git merge-tree --write-tree HEAD origin/skDevs` could not complete because Git could not add an object to `.git/objects` under the managed filesystem permissions. It therefore produced no authoritative merge-tree result. Since the comparison ref is a direct child of the common ancestor, the committed-side textual conflict expectation is low; the logical conflict assessment in `05_CONFLICT_ANALYSIS.md` is based on the actual file overlap and architecture review instead.

## Initial recommendation

Do not merge the commit wholesale. Use a staged hybrid/manual integration after the current `aniruddh` work is committed or otherwise backed up by the owning developer. First extract and test the provider-neutral concepts (code indexing and memory interfaces), keep SQLite/local defaults, and make PostgreSQL opt-in. Reconcile the overlapping agent/state/frontend files manually against the current recovery and multi-provider architecture. The detailed decision per feature is in `07_RECOMMENDED_INTEGRATION_PLAN.md`.

