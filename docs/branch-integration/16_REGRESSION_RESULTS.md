# Regression Results

## Post-integration validation

| Check | Result |
|---|---|
| Backend complete pytest | 157 passed, 178 warnings, 78.14s |
| New index/memory unit tests | Passed |
| New index/memory API tests | Passed |
| Mock gateway indexed-context evidence | Passed |
| Frontend Vitest | 17 files, 29 tests passed |
| TypeScript and Electron typecheck | Passed |
| Color check | Passed |
| Production build | Passed |
| pip check | No broken requirements |
| PostgreSQL default | SQLite confirmed |
| PostgreSQL unavailable path | Clear configuration error confirmed |

Warnings are existing framework/deprecation and React test act warnings; no assertion was weakened or test removed. The known Windows browser terminal E2E issue remains untested/unresolved and is not marked passed.

New regression coverage includes incremental file modification/deletion, symbol lookup, indexed search/context, ignored and sensitive-file exclusion, memory approval/rejection/duplicate/secret/workspace isolation, SQLite default behavior and explicit unavailable PostgreSQL behavior.
