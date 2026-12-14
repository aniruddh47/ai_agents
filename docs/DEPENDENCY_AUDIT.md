# Dependency audit

Validation date: 2026-12-09

| Audit | Result |
|---|---|
| `.venv\Scripts\python.exe -m pip check` | PASS: no broken requirements |
| `.venv\Scripts\python.exe -m pip_audit --format markdown` | BLOCKED: `pip-audit` is not installed in `.venv` |
| `npm.cmd audit --omit=dev --json` | BLOCKED: npm advisory endpoint was unavailable from this environment |

The application dependency files use pinned Python versions and exact direct
frontend versions. A network-enabled maintainer run should install the pinned
audit tool, run both audits, attach the complete results, and address any
reported advisories before release packaging.
