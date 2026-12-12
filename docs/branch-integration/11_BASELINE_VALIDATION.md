# Baseline Validation

Baseline was run after the verified backup and before feature integration. No live LLM calls were made.

| Check | Result |
|---|---|
| Python | 3.12.10 |
| Backend pytest | 144 passed, 166 warnings |
| Frontend Vitest | 17 files, 29 tests passed |
| TypeScript and Electron typecheck | Passed |
| Color check | Passed |
| Production build | Passed |
| pip check | No broken requirements |
| PostgreSQL driver | Not installed; optional runtime not exercised |

The known Windows browser terminal E2E issue remains separate and unresolved. Historical baseline numbers were re-run; they were not assumed to be current.
