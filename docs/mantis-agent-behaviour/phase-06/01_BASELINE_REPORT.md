# Phase 0.6 Baseline Report

Date: 2026-12-15. Branch: `aniruddh`.

The worktree was inspected before edits. Existing `.vscode/settings.json` was already modified and was preserved. No commit, push, branch switch, reset, merge, rebase, or live model call was performed.

Independent baseline:

- Backend: 154 passed, 3 failures in the first full run. The failures were flaky Windows worker timing failures in `test_phase11a_recovery.py`.
- Frontend Vitest: 17 files, 29 tests passed.
- TypeScript/Electron typecheck: passed.
- Existing reports described the earlier Phase 0 state as 144 backend tests passed and a known Windows browser-terminal E2E issue; those results were not reused as the current baseline.

The baseline failures were reproduced as worker startup/concurrency timing failures. Focused reruns passed after the worker index lifecycle was isolated per durable run.
